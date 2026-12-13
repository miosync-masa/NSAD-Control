#!/usr/bin/env python3
"""Shared independent audit gate evaluator and recursive strict verdict engine.

Contract:
- Never hardcodes an overall ``GO`` verdict or ``0`` exit code.
- Evaluates every mandatory audit check against recursively type-checked raw JSON evidence.
- Enforces strict recursive container & scalar validation (no Python coercive equality):
    * ``bool`` vs ``int`` confusion (e.g. ``1`` for ``true``) -> ``EvidenceSchemaError``
    * ``int`` vs ``float`` confusion (e.g. ``1.0`` for ``1`` or ``2275`` for ``2275.0``) -> ``EvidenceSchemaError``
    * non-finite JSON constants (``NaN``, ``Infinity``, ``-Infinity``) -> ``EvidenceSchemaError``
    * missing required keys or unexpected extra keys in objects -> ``EvidenceSchemaError``
    * invalid array elements or nested malformed types -> ``EvidenceSchemaError``
- Enforces F01 minimal approval scope for P1.1/P2 summarizers: only ``Standard`` is
  approvable; host CPU eligibility, ``execution_info`` route selection, and developer
  ``Optimized`` records are retained strictly as diagnostic facts and never promoted
  to completed independent audit execution.
- Enforces F02 mandatory route evidence: per-case ``execution_paths`` requirements
  (missing -> ``INDETERMINATE``; contradictory/unintended fallback -> ``NO-GO``),
  separate derivation of route selection vs independent audit completion, zero
  ``false -> true`` overwrites, and zero backfilling of fields absent in historical raw JSONs.
- Distinguishes:
    * ``PASS``: mandatory check verified against recursively typed raw evidence.
    * ``FAIL``: mandatory assertion failed, cross-evidence contradiction found,
      or ``critical``/``major`` finding recorded -> overall ``NO-GO`` (exit 1).
    * ``INDETERMINATE``: missing raw file, malformed JSON, missing/extra key,
      invalid value or nested element type, unsupported option, or required item
      unexecuted -> overall ``INDETERMINATE`` (exit 2 unless another check is ``FAIL``).
    * ``UNEXECUTED``: item belonging to the broader route/environment matrix
      that was not independently executed in full; excluded from ``approved_scope``
      and ``approved_routes`` (and causes ``INDETERMINATE`` when required via CLI).
    * ``OUT_OF_SCOPE``: item explicitly outside the phase/PR specification,
      kept separate from ``UNEXECUTED`` items.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import json
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EXPECTED_WHEEL_SHA256 = "df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0"
EXPECTED_NSAD_SOURCE_COMMIT = "cc892877e63a3080b7bddf575c0b965f155cbbb3"
EXPECTED_WHEEL_FILES_COUNT = 84

VALID_ROUTES: frozenset[str] = frozenset({"Standard", "Optimized"})

PR15_CASE_EXECUTION_PATH_KEYS: dict[str, tuple[str, ...]] = {
    "retry_unsynced_ancestor": ("execution_paths",),
    "interrupted_auto_rotation": ("worker_execution_paths", "recovery_execution_paths"),
    "unsynced_publication_after_process_death": ("execution_paths", "recovered_execution_paths"),
}
PR16_CASE_EXECUTION_PATH_KEYS: dict[str, tuple[str, ...]] = {
    "nested_parent_creation": ("execution_paths",),
    "cold_restart_after_root_parent_error": ("execution_paths",),
    "contender_during_unresolved_publication": ("owner_execution_paths",),
}
PR17_CASE_EXECUTION_PATH_KEYS: dict[str, tuple[str, ...]] = {
    "contend_at_catalog_commit": ("execution_paths",),
    "alias_after_failed_root_parent": ("execution_paths",),
    "healthy_alias_immediate_restore": ("execution_paths",),
}

EXIT_GO = 0
EXIT_NO_GO = 1
EXIT_INDETERMINATE = 2


class EvidenceSchemaError(Exception):
    """Raised when raw evidence is missing, unreadable, malformed, or ill-typed."""


class EvidenceFailureError(Exception):
    """Raised when well-typed raw evidence violates a mandatory audit assertion."""


def is_strict_bool(value: Any) -> bool:
    return type(value) is bool


def is_strict_int(value: Any) -> bool:
    return type(value) is int


def is_strict_float(value: Any) -> bool:
    return type(value) is float and math.isfinite(value)


def is_strict_str(value: Any) -> bool:
    return type(value) is str


def sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _reject_nonfinite_json_constant(token: str) -> Any:
    raise EvidenceSchemaError(f"non-finite JSON constant {token!r} is forbidden")


def validate_well_formed_json_tree(value: Any, label: str) -> None:
    """Recursively verify that a parsed JSON tree has only strict finite JSON types."""
    val_type = type(value)
    if value is None or val_type in (bool, int, str):
        return
    if val_type is float:
        if not math.isfinite(value):
            raise EvidenceSchemaError(f"{label}: expected finite float, got {value!r}")
        return
    if val_type is list:
        for idx, item in enumerate(value):
            validate_well_formed_json_tree(item, f"{label}[{idx}]")
        return
    if val_type is dict:
        for key, sub in value.items():
            if type(key) is not str or not key:
                raise EvidenceSchemaError(f"{label}: expected non-empty str object key, got {key!r}")
            validate_well_formed_json_tree(sub, f"{label}.{key}")
        return
    raise EvidenceSchemaError(f"{label}: unsupported value type {val_type.__name__}")


def load_strict_json_object(raw_text: str, label: str) -> dict[str, Any]:
    """Parse JSON text strictly (forbidding NaN/Infinity) and require a top-level object."""
    try:
        parsed = json.loads(raw_text, parse_constant=_reject_nonfinite_json_constant)
    except json.JSONDecodeError as exc:
        raise EvidenceSchemaError(
            f"{label}: malformed JSON at line {exc.lineno} col {exc.colno} ({exc.msg})"
        ) from exc
    if type(parsed) is not dict:
        raise EvidenceSchemaError(f"{label}: top-level JSON value must be an object, got {type(parsed).__name__}")
    validate_well_formed_json_tree(parsed, label)
    return parsed


def require_dict(
    value: Any,
    label: str,
    *,
    non_empty: bool = False,
    required_keys: Iterable[str] | None = None,
    optional_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    if type(value) is not dict:
        raise EvidenceSchemaError(f"{label}: expected JSON object (dict), got {type(value).__name__}")
    for key in value:
        if type(key) is not str or not key:
            raise EvidenceSchemaError(f"{label}: expected non-empty str key, got {key!r}")
    if non_empty and not value:
        raise EvidenceSchemaError(f"{label}: expected non-empty JSON object")
    if required_keys is not None:
        req = tuple(required_keys)
        missing = [k for k in req if k not in value]
        if missing:
            raise EvidenceSchemaError(f"{label}: missing required keys {missing!r}")
        allowed = set(req) | set(optional_keys or ())
        extra = [k for k in value if k not in allowed]
        if extra:
            raise EvidenceSchemaError(f"{label}: unexpected extra keys {extra!r}")
    elif optional_keys is not None:
        allowed = set(optional_keys)
        extra = [k for k in value if k not in allowed]
        if extra:
            raise EvidenceSchemaError(f"{label}: unexpected extra keys {extra!r}")
    return value


def require_list(
    value: Any,
    label: str,
    *,
    non_empty: bool = False,
    elem_validator: Callable[[Any, str], Any] | None = None,
) -> list[Any]:
    if type(value) is not list:
        raise EvidenceSchemaError(f"{label}: expected JSON array (list), got {type(value).__name__}")
    if non_empty and not value:
        raise EvidenceSchemaError(f"{label}: expected non-empty JSON array")
    if elem_validator is not None:
        for idx, item in enumerate(value):
            elem_validator(item, f"{label}[{idx}]")
    return value


def require_typed_map[T](
    value: Any,
    label: str,
    value_validator: Callable[[Any, str], T],
    *,
    non_empty: bool = False,
    exact_keys: Iterable[str] | None = None,
    allowed_keys: Iterable[str] | None = None,
) -> dict[str, T]:
    obj = require_dict(
        value,
        label,
        non_empty=non_empty,
        required_keys=exact_keys,
        optional_keys=allowed_keys if exact_keys is None else None,
    )
    out: dict[str, T] = {}
    for key, sub in obj.items():
        out[key] = value_validator(sub, f"{label}.{key}")
    return out


def require_typed_list[T](
    value: Any,
    label: str,
    elem_validator: Callable[[Any, str], T],
    *,
    non_empty: bool = False,
    expected_len: int | None = None,
) -> list[T]:
    arr = require_list(value, label, non_empty=non_empty)
    out = [elem_validator(item, f"{label}[{idx}]") for idx, item in enumerate(arr)]
    if expected_len is not None and len(out) != expected_len:
        raise EvidenceFailureError(f"{label}: expected array length {expected_len}, got {len(out)}")
    return out


def require_bool(value: Any, label: str) -> bool:
    if not is_strict_bool(value):
        raise EvidenceSchemaError(f"{label}: expected strict bool, got {type(value).__name__} ({value!r})")
    return value


def require_int(value: Any, label: str, *, min_value: int | None = None) -> int:
    if not is_strict_int(value):
        raise EvidenceSchemaError(f"{label}: expected strict int, got {type(value).__name__} ({value!r})")
    if min_value is not None and value < min_value:
        raise EvidenceSchemaError(f"{label}: expected int >= {min_value}, got {value}")
    return value


def require_float(value: Any, label: str, *, min_value: float | None = None) -> float:
    if not is_strict_float(value):
        raise EvidenceSchemaError(f"{label}: expected strict finite float, got {type(value).__name__} ({value!r})")
    if min_value is not None and value < min_value:
        raise EvidenceSchemaError(f"{label}: expected float >= {min_value}, got {value}")
    return value


def require_str(value: Any, label: str, *, non_empty: bool = True) -> str:
    if not is_strict_str(value):
        raise EvidenceSchemaError(f"{label}: expected str, got {type(value).__name__}")
    if non_empty and not value.strip():
        raise EvidenceSchemaError(f"{label}: expected non-empty str")
    return value


def require_optional_str(value: Any, label: str, *, non_empty: bool = True) -> str | None:
    if value is None:
        return None
    return require_str(value, label, non_empty=non_empty)


def get_path(obj: Any, keys: tuple[str, ...], root_label: str) -> Any:
    cur = obj
    traversed: list[str] = [root_label]
    for key in keys:
        cur_dict = require_dict(cur, ".".join(traversed))
        if key not in cur_dict:
            raise EvidenceSchemaError(f"{'.'.join(traversed)}: missing required key {key!r}")
        cur = cur_dict[key]
        traversed.append(key)
    return cur


def assert_true(cond: bool, message: str) -> None:
    if not is_strict_bool(cond):
        raise EvidenceSchemaError(f"assert_true predicate must be strict bool, got {type(cond).__name__} ({cond!r})")
    if not cond:
        raise EvidenceFailureError(message)


def validate_strict_container_types(actual: Any, expected: Any, label: str) -> None:
    """Recursively verify exact runtime types, dict key sets, and array element types."""
    if type(actual) is not type(expected):
        raise EvidenceSchemaError(
            f"{label}: expected strict type {type(expected).__name__}, got {type(actual).__name__} ({actual!r})"
        )
    if type(expected) is float:
        if not math.isfinite(actual) or not math.isfinite(expected):
            raise EvidenceSchemaError(f"{label}: expected finite float, got {actual!r}")
        return
    if type(expected) is dict:
        for key in actual:
            if type(key) is not str or not key:
                raise EvidenceSchemaError(f"{label}: expected non-empty str key, got {key!r}")
        missing = [k for k in expected if k not in actual]
        extra = [k for k in actual if k not in expected]
        if missing or extra:
            raise EvidenceSchemaError(
                f"{label}: dictionary key mismatch (missing={missing!r}, unexpected={extra!r})"
            )
        for key, exp_val in expected.items():
            validate_strict_container_types(actual[key], exp_val, f"{label}.{key}")
        return
    if type(expected) in (list, tuple):
        if len(actual) == len(expected):
            for idx, (act_el, exp_el) in enumerate(zip(actual, expected, strict=True)):
                validate_strict_container_types(act_el, exp_el, f"{label}[{idx}]")
            return
        if expected:
            elem_types = {type(x) for x in expected}
            if len(elem_types) == 1:
                exemplar = expected[0]
                for idx, act_el in enumerate(actual):
                    validate_strict_container_types(act_el, exemplar, f"{label}[{idx}]")
            else:
                for idx in range(min(len(actual), len(expected))):
                    validate_strict_container_types(actual[idx], expected[idx], f"{label}[{idx}]")
        return
    if type(expected) in (set, frozenset):
        if expected:
            elem_types = {type(x) for x in expected}
            if len(elem_types) == 1:
                exp_t = next(iter(elem_types))
                for act_el in actual:
                    if type(act_el) is not exp_t:
                        raise EvidenceSchemaError(
                            f"{label}: expected set element of strict type {exp_t.__name__}, "
                            f"got {type(act_el).__name__} ({act_el!r})"
                        )


def _assert_strict_values_equal(actual: Any, expected: Any, label: str) -> None:
    if type(expected) is dict:
        for key, exp_val in expected.items():
            _assert_strict_values_equal(actual[key], exp_val, f"{label}.{key}")
        return
    if type(expected) in (list, tuple):
        if len(actual) != len(expected):
            raise EvidenceFailureError(
                f"{label}: expected length {len(expected)} ({expected!r}), got length {len(actual)} ({actual!r})"
            )
        for idx, (act_el, exp_el) in enumerate(zip(actual, expected, strict=True)):
            _assert_strict_values_equal(act_el, exp_el, f"{label}[{idx}]")
        return
    if actual != expected:
        raise EvidenceFailureError(f"{label}: expected {expected!r}, got {actual!r}")


def assert_equal(actual: Any, expected: Any, label: str) -> None:
    """Recursively enforce strict type/key/element identity before comparing values."""
    validate_strict_container_types(actual, expected, label)
    _assert_strict_values_equal(actual, expected, label)


def validate_execution_info(value: Any, label: str) -> dict[str, Any]:
    """Recursively validate an NSAD ``execution_info`` dictionary."""
    info = require_dict(value, label, required_keys=("path", "reason", "environment"))
    path = require_str(info["path"], f"{label}.path")
    if path not in ("Standard", "Optimized"):
        raise EvidenceSchemaError(f"{label}.path: expected 'Standard' or 'Optimized', got {path!r}")
    require_str(info["reason"], f"{label}.reason", non_empty=False)
    env = require_dict(
        info["environment"],
        f"{label}.environment",
        required_keys=("python", "machine", "system", "cpu", "libraries", "pools", "array_api_dispatch"),
    )
    for sk in ("python", "machine", "system", "cpu"):
        require_str(env[sk], f"{label}.environment.{sk}")
    require_typed_map(env["libraries"], f"{label}.environment.libraries", require_str, non_empty=True)
    require_bool(env["array_api_dispatch"], f"{label}.environment.array_api_dispatch")

    def _validate_pool(pool_val: Any, pool_label: str) -> dict[str, Any]:
        pool = require_dict(
            pool_val,
            pool_label,
            required_keys=("internal_api", "version", "num_threads", "architecture", "threading_layer"),
        )
        require_str(pool["internal_api"], f"{pool_label}.internal_api")
        require_optional_str(pool["version"], f"{pool_label}.version")
        require_int(pool["num_threads"], f"{pool_label}.num_threads", min_value=1)
        require_optional_str(pool["architecture"], f"{pool_label}.architecture")
        require_optional_str(pool["threading_layer"], f"{pool_label}.threading_layer")
        return pool

    require_typed_list(env["pools"], f"{label}.environment.pools", _validate_pool)
    return info


def require_route_token(value: Any, label: str, *, expected_route: str | None = None) -> str:
    """Require a strict valid route name ('Standard' or 'Optimized'), failing closed on mismatch."""
    token = require_str(value, label)
    if token not in VALID_ROUTES:
        raise EvidenceSchemaError(f"{label}: expected 'Standard' or 'Optimized', got {token!r}")
    if expected_route is not None:
        assert_equal(token, expected_route, label)
    return token


def require_engine_execution_paths(
    value: Any,
    label: str,
    *,
    expected_route: str | None = "Standard",
) -> dict[str, str]:
    """Require strict {'core': <route>, 'phase2': <route>} execution_paths object."""
    obj = require_dict(value, label, required_keys=("core", "phase2"))
    c_route = require_route_token(obj["core"], f"{label}.core")
    p_route = require_route_token(obj["phase2"], f"{label}.phase2")
    out = {"core": c_route, "phase2": p_route}
    if expected_route is not None:
        assert_equal(out, {"core": expected_route, "phase2": expected_route}, label)
    return out


def validate_pr_case_execution_paths(
    obj: dict[str, Any],
    label: str,
    case_path_spec: Mapping[str, tuple[str, ...]],
    *,
    expected_route: str = "Standard",
) -> dict[str, dict[str, dict[str, str]]]:
    """Validate PR #15/#16/#17 three-case probe JSON with mandatory per-case execution_paths."""
    require_dict(obj, label, required_keys=("route", "cases", "all_passed"))
    require_route_token(obj["route"], f"{label}.route", expected_route=expected_route)
    assert_true(require_bool(obj["all_passed"], f"{label}.all_passed"), f"{label}.all_passed is False")
    expected_cases = tuple(case_path_spec.keys())
    cases = require_dict(obj["cases"], f"{label}.cases", required_keys=expected_cases)
    verified: dict[str, dict[str, dict[str, str]]] = {}
    for ck, req_path_keys in case_path_spec.items():
        cd = require_dict(cases[ck], f"{label}.cases.{ck}", non_empty=True)
        if "pass" not in cd:
            raise EvidenceSchemaError(f"{label}.cases.{ck}: missing required key 'pass'")
        assert_true(require_bool(cd["pass"], f"{label}.cases.{ck}.pass"), f"{label}.cases.{ck}.pass is False")
        case_verified: dict[str, dict[str, str]] = {}
        for pk in req_path_keys:
            if pk not in cd:
                raise EvidenceSchemaError(f"{label}.cases.{ck}: missing mandatory route key {pk!r}")
            case_verified[pk] = require_engine_execution_paths(
                cd[pk], f"{label}.cases.{ck}.{pk}", expected_route=expected_route
            )
        for pk, pv in cd.items():
            if pk not in case_verified and pk.endswith("execution_paths"):
                case_verified[pk] = require_engine_execution_paths(
                    pv, f"{label}.cases.{ck}.{pk}", expected_route=expected_route
                )
        verified[ck] = case_verified
    return verified


def validate_d3_host_routes_diagnostic(d3: dict[str, Any], label: str) -> dict[str, Any]:
    """Validate QA-D3 host route-eligibility diagnostic JSON without promoting to audit completion.

    Strictly preserves explicit ``false`` booleans, leaves absent historical fields as ``None``
    (never backfilled), and rejects route contradictions or unintended fallbacks with ``NO-GO``.
    """
    require_dict(
        d3,
        label,
        required_keys=(
            "host_cpu_model",
            "platform",
            "requested_Optimized_result",
            "developer_submitted_epyc_optimized_record_consistency",
        ),
    )
    host_cpu_model = require_str(d3["host_cpu_model"], f"{label}.host_cpu_model")
    host_platform = require_str(d3["platform"], f"{label}.platform")
    req_opt = require_dict(
        d3["requested_Optimized_result"],
        f"{label}.requested_Optimized_result",
        required_keys=(
            "core_execution_info",
            "phase2_execution_info",
            "genuine_optimized_eligible",
            "qa_verdict_for_optimized_on_this_host",
        ),
        optional_keys=(
            "cpu_model_eligible",
            "runtime_environment_eligible",
            "route_selected_without_fallback",
            "independent_optimized_audit_completed",
            "standard_control_result",
            "synthetic_engine_verification",
        ),
    )
    core_info = validate_execution_info(req_opt["core_execution_info"], f"{label}.core_execution_info")
    p2_info = validate_execution_info(req_opt["phase2_execution_info"], f"{label}.phase2_execution_info")
    c_path = core_info["path"]
    p_path = p2_info["path"]
    eligible = require_bool(req_opt["genuine_optimized_eligible"], f"{label}.genuine_optimized_eligible")
    qa_v = require_str(req_opt["qa_verdict_for_optimized_on_this_host"], f"{label}.qa_verdict")

    recorded_cpu_eligible: bool | None = None
    if "cpu_model_eligible" in req_opt:
        recorded_cpu_eligible = require_bool(req_opt["cpu_model_eligible"], f"{label}.cpu_model_eligible")
        if not recorded_cpu_eligible and eligible:
            raise EvidenceFailureError(
                f"{label}: contradictory eligibility (cpu_model_eligible=False but genuine_optimized_eligible=True)"
            )

    recorded_rt_eligible: bool | None = None
    if "runtime_environment_eligible" in req_opt:
        recorded_rt_eligible = require_bool(
            req_opt["runtime_environment_eligible"], f"{label}.runtime_environment_eligible"
        )
        assert_equal(recorded_rt_eligible, eligible, f"{label}.runtime_environment_eligible vs genuine_optimized")

    # Derive actual route selection solely from engine execution_info["path"], separate from eligibility!
    derived_route_selected = c_path == "Optimized" and p_path == "Optimized"

    if eligible:
        # Requesting NSAD_GATE1_PATH=Optimized on an eligible runtime environment must not fall back!
        assert_equal(c_path, "Optimized", f"{label}.core_execution_info.path when genuine_optimized_eligible=True")
        assert_equal(p_path, "Optimized", f"{label}.phase2_execution_info.path when genuine_optimized_eligible=True")
    else:
        assert_equal(c_path, "Standard", f"{label}.core_execution_info.path when genuine_optimized_eligible=False")
        assert_equal(p_path, "Standard", f"{label}.phase2_execution_info.path when genuine_optimized_eligible=False")

    recorded_route_selected: bool | None = None
    if "route_selected_without_fallback" in req_opt:
        recorded_route_selected = require_bool(
            req_opt["route_selected_without_fallback"], f"{label}.route_selected_without_fallback"
        )
        # Never overwrite an explicit False with True; mismatch with execution_info.path is a NO-GO contradiction!
        assert_equal(
            recorded_route_selected,
            derived_route_selected,
            f"{label}.route_selected_without_fallback vs execution_info.path",
        )

    recorded_indep_opt_done: bool | None = None
    if "independent_optimized_audit_completed" in req_opt:
        recorded_indep_opt_done = require_bool(
            req_opt["independent_optimized_audit_completed"], f"{label}.independent_optimized_audit_completed"
        )

    if not derived_route_selected:
        assert_true(
            "NOT_EXECUTED" in qa_v or "FALLBACK_NOT_COUNTED" in qa_v,
            f"Host falling back to Standard must not claim Optimized execution, got {qa_v!r}",
        )

    if "standard_control_result" in req_opt:
        std_ctrl = require_dict(
            req_opt["standard_control_result"],
            f"{label}.standard_control_result",
            required_keys=("core_execution_info", "phase2_execution_info", "standard_selected_on_both"),
        )
        sc_info = validate_execution_info(std_ctrl["core_execution_info"], f"{label}.std_ctrl.core")
        sp_info = validate_execution_info(std_ctrl["phase2_execution_info"], f"{label}.std_ctrl.phase2")
        assert_equal(sc_info["path"], "Standard", f"{label}.std_ctrl.core.path")
        assert_equal(sp_info["path"], "Standard", f"{label}.std_ctrl.phase2.path")
        assert_true(
            require_bool(std_ctrl["standard_selected_on_both"], f"{label}.std_ctrl.standard_selected_on_both"),
            f"{label}.std_ctrl.standard_selected_on_both is False",
        )

    if "synthetic_engine_verification" in req_opt:
        sev = require_dict(
            req_opt["synthetic_engine_verification"],
            f"{label}.synthetic_engine_verification",
            required_keys=(
                "reference_rows",
                "evaluation_rows",
                "core_reference_sufficient",
                "phase2_reference_sufficient",
                "core_valid_frames",
                "phase2_valid_frames",
                "core_flush_completed",
                "phase2_flush_completed",
            ),
        )
        require_int(sev["reference_rows"], f"{label}.sev.reference_rows", min_value=200)
        ev_rows = require_int(sev["evaluation_rows"], f"{label}.sev.evaluation_rows", min_value=1)
        assert_true(require_bool(sev["core_reference_sufficient"], f"{label}.sev.core_suff"), "core_suff False")
        assert_true(require_bool(sev["phase2_reference_sufficient"], f"{label}.sev.p2_suff"), "p2_suff False")
        assert_equal(require_int(sev["core_valid_frames"], f"{label}.sev.c_valid"), ev_rows, "sev.core_valid_frames")
        assert_equal(require_int(sev["phase2_valid_frames"], f"{label}.sev.p_valid"), ev_rows, "sev.p2_valid_frames")
        assert_true(require_bool(sev["core_flush_completed"], f"{label}.sev.c_flush"), "core_flush False")
        assert_true(require_bool(sev["phase2_flush_completed"], f"{label}.sev.p_flush"), "phase2_flush False")

    dev_rec = require_dict(
        d3["developer_submitted_epyc_optimized_record_consistency"],
        f"{label}.developer_submitted_epyc_optimized_record_consistency",
        required_keys=("submitted_optimized_keys", "submitted_optimized_summary", "submitted_standard_summary"),
    )
    require_typed_list(dev_rec["submitted_optimized_keys"], f"{label}.submitted_optimized_keys", require_str)
    require_dict(dev_rec["submitted_optimized_summary"], f"{label}.submitted_optimized_summary")
    require_dict(dev_rec["submitted_standard_summary"], f"{label}.submitted_standard_summary")

    return {
        "recorded_in_raw_json": True,
        "host_cpu_model": host_cpu_model,
        "platform": host_platform,
        # Legacy genuine_optimized_eligible is the combined runtime verdict.
        # Without a CPU-specific measurement we cannot attribute a fallback to the CPU.
        "host_cpu_eligible": recorded_cpu_eligible,
        "host_runtime_eligible": eligible,
        "recorded_cpu_model_eligible": recorded_cpu_eligible,
        "recorded_runtime_environment_eligible": recorded_rt_eligible,
        "selected_execution_paths": {"core": c_path, "phase2": p_path},
        "route_selection_verified_without_fallback": derived_route_selected,
        "recorded_route_selected_without_fallback": recorded_route_selected,
        "recorded_independent_optimized_audit_completed": recorded_indep_opt_done,
        "independent_audit_completed": False,
        "independently_executed": False,
    }


def optimized_audit_unexecuted_reason(diag: Mapping[str, Any] | None) -> str:
    """Describe the host probe separately from the independent audit decision."""
    if diag is None:
        observation = "有効なホスト経路診断なし"
    elif diag["route_selection_verified_without_fallback"]:
        observation = "Core・Phase 2 ともに Optimized を選択"
    elif diag["host_cpu_eligible"] is True:
        observation = "CPU は適格、実行環境は非適格のため Standard にフォールバック"
    elif diag["host_cpu_eligible"] is False:
        observation = "CPU は非適格のため Standard にフォールバック"
    else:
        observation = "CPU 単独の適格性は未記録、Standard にフォールバック"
    return f"{observation}。実 Optimized の独立監査は未実施。承認対象は Standard のみ。"


def validate_findings_payload(raw_findings: Any, label: str = "findings_json") -> dict[str, list[dict[str, Any]]]:
    """Recursively validate a findings override payload ``{critical, major, minor, observations}``."""
    buckets = ("critical", "major", "minor", "observations")
    obj = require_dict(raw_findings, label, required_keys=buckets)

    def _validate_finding_item(item: Any, item_label: str) -> dict[str, Any]:
        fdict = require_dict(item, item_label, non_empty=True)
        if "id" not in fdict:
            raise EvidenceSchemaError(f"{item_label}: missing required key 'id'")
        require_str(fdict["id"], f"{item_label}.id")
        for fk, fv in fdict.items():
            require_str(fv, f"{item_label}.{fk}")
        return fdict

    return {b: require_typed_list(obj[b], f"{label}.{b}", _validate_finding_item) for b in buckets}


class RawEvidenceStore:
    """Loads and caches JSON evidence files while distinguishing missing/corrupt files."""

    def __init__(self, raw_dir: Path) -> None:
        self.raw_dir = raw_dir.resolve()
        self._cache: dict[Path, dict[str, Any]] = {}
        self._errors: dict[Path, str] = {}

    def load_path(self, path: Path, label: str | None = None) -> dict[str, Any]:
        resolved = path.resolve()
        tag = label or path.name
        if resolved in self._cache:
            return self._cache[resolved]
        if resolved in self._errors:
            raise EvidenceSchemaError(self._errors[resolved])
        if not resolved.exists():
            msg = f"{tag}: missing required evidence file {resolved}"
            self._errors[resolved] = msg
            raise EvidenceSchemaError(msg)
        if not resolved.is_file():
            msg = f"{tag}: evidence path is not a regular file {resolved}"
            self._errors[resolved] = msg
            raise EvidenceSchemaError(msg)
        try:
            raw_text = resolved.read_text(encoding="utf-8")
        except OSError as exc:
            msg = f"{tag}: unreadable evidence file ({exc})"
            self._errors[resolved] = msg
            raise EvidenceSchemaError(msg) from exc
        try:
            parsed = load_strict_json_object(raw_text, tag)
        except EvidenceSchemaError as exc:
            self._errors[resolved] = str(exc)
            raise
        self._cache[resolved] = parsed
        return parsed

    def load(self, filename: str) -> dict[str, Any]:
        return self.load_path(self.raw_dir / filename, label=filename)

    def has_file(self, filename: str) -> bool:
        return (self.raw_dir / filename).is_file()


def verify_local_wheel_provenance(
    repo_root: Path,
    *,
    pin_path: Path | None = None,
    vendor_wheel_path: Path | None = None,
    distribution_name: str = "lambda3-detector",
) -> dict[str, Any]:
    """Independently verify deploy/nsad_pin.json, vendor wheel SHA-256, and 84 installed files."""
    pin_file = (pin_path or (repo_root / "deploy" / "nsad_pin.json")).resolve()
    if not pin_file.is_file():
        raise EvidenceSchemaError(f"nsad_pin.json missing at {pin_file}")
    pin_obj = load_strict_json_object(pin_file.read_text(encoding="utf-8"), "nsad_pin.json")
    require_dict(
        pin_obj,
        "nsad_pin.json",
        required_keys=(
            "source_repository",
            "source_commit",
            "source_label",
            "frozen_tag",
            "frozen_tag_commit",
            "distribution",
            "version",
            "wheel_filename",
            "wheel_sha256",
        ),
    )
    for pk, pv in pin_obj.items():
        require_str(pv, f"nsad_pin.json.{pk}")
    pin_sha = pin_obj["wheel_sha256"]
    pin_commit = pin_obj["source_commit"]
    wheel_name = pin_obj["wheel_filename"]
    assert_equal(pin_sha, EXPECTED_WHEEL_SHA256, "nsad_pin.json.wheel_sha256")
    assert_equal(pin_commit, EXPECTED_NSAD_SOURCE_COMMIT, "nsad_pin.json.source_commit")

    wheel_file = (vendor_wheel_path or (repo_root / "vendor" / "nsad" / wheel_name)).resolve()
    if not wheel_file.is_file():
        raise EvidenceSchemaError(f"pinned wheel file missing at {wheel_file}")
    vendor_sha = sha256_path(wheel_file)
    assert_equal(vendor_sha, EXPECTED_WHEEL_SHA256, "vendor wheel SHA-256")

    try:
        dist = importlib.metadata.distribution(distribution_name)
    except importlib.metadata.PackageNotFoundError as exc:
        raise EvidenceSchemaError(f"distribution {distribution_name!r} not installed in active Python") from exc

    direct_url_raw = dist.read_text("direct_url.json")
    if not direct_url_raw:
        raise EvidenceSchemaError(f"{distribution_name}: missing PEP 610 direct_url.json")
    direct_info = load_strict_json_object(direct_url_raw, f"{distribution_name}.direct_url.json")
    archive_info = require_dict(direct_info.get("archive_info"), "direct_url.archive_info")
    hashes = require_dict(archive_info.get("hashes") or {}, "direct_url.archive_info.hashes")
    installed_sha = hashes.get("sha256")
    if not is_strict_str(installed_sha):
        legacy = archive_info.get("hash", "")
        if is_strict_str(legacy) and legacy.startswith("sha256="):
            installed_sha = legacy.split("=", 1)[1]
    if not is_strict_str(installed_sha) or not installed_sha:
        raise EvidenceSchemaError(f"{distribution_name}: sha256 missing in direct_url.json")
    assert_equal(installed_sha, EXPECTED_WHEEL_SHA256, "PEP 610 installed wheel SHA-256")

    checked = 0
    mismatched = 0
    missing = 0
    for entry in dist.files or []:
        if entry.hash is None or entry.hash.mode != "sha256":
            continue
        located = Path(dist.locate_file(entry))
        if not located.is_file():
            missing += 1
            continue
        digest = base64.urlsafe_b64encode(hashlib.sha256(located.read_bytes()).digest()).rstrip(b"=").decode("ascii")
        checked += 1
        if digest != entry.hash.value:
            mismatched += 1
    assert_equal(missing, 0, "installed wheel missing files")
    assert_equal(mismatched, 0, "installed wheel mismatched files")
    assert_equal(checked, EXPECTED_WHEEL_FILES_COUNT, "installed wheel verified file count")

    return {
        "wheel_sha256": vendor_sha,
        "installed_wheel_sha256": installed_sha,
        "wheel_sha256_matches_pin": True,
        "installed_wheel_files_verified": checked,
        "source_commit": pin_commit,
    }


@dataclass
class CheckOutcome:
    check_id: str
    description: str
    category: str  # "required" | "unexecuted_scoped" | "out_of_scope"
    status: str  # "PASS" | "FAIL" | "INDETERMINATE" | "UNEXECUTED" | "OUT_OF_SCOPE"
    detail: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "check_id": self.check_id,
            "description": self.description,
            "category": self.category,
            "status": self.status,
        }
        if self.detail:
            payload["detail"] = self.detail
        if self.metrics:
            payload["metrics"] = self.metrics
        return payload


class AuditGateRunner:
    """Collects mandatory checks, unexecuted scoped items, and out-of-scope exclusions."""

    def __init__(self) -> None:
        self.outcomes: list[CheckOutcome] = []

    def run_required(
        self,
        check_id: str,
        description: str,
        fn: Callable[[], dict[str, Any] | None],
    ) -> CheckOutcome:
        try:
            metrics = fn() or {}
            outcome = CheckOutcome(
                check_id=check_id,
                description=description,
                category="required",
                status="PASS",
                metrics=metrics,
            )
        except EvidenceFailureError as exc:
            outcome = CheckOutcome(
                check_id=check_id,
                description=description,
                category="required",
                status="FAIL",
                detail=str(exc),
            )
        except EvidenceSchemaError as exc:
            outcome = CheckOutcome(
                check_id=check_id,
                description=description,
                category="required",
                status="INDETERMINATE",
                detail=str(exc),
            )
        self.outcomes.append(outcome)
        return outcome

    def add_unexecuted(
        self,
        check_id: str,
        description: str,
        reason: str,
        *,
        required: bool = False,
    ) -> CheckOutcome:
        if required:
            outcome = CheckOutcome(
                check_id=check_id,
                description=description,
                category="required",
                status="UNEXECUTED",
                detail=f"Required item was not executed: {reason}",
            )
        else:
            outcome = CheckOutcome(
                check_id=check_id,
                description=description,
                category="unexecuted_scoped",
                status="UNEXECUTED",
                detail=reason,
            )
        self.outcomes.append(outcome)
        return outcome

    def add_out_of_scope(self, item_id: str, description: str, rationale: str) -> CheckOutcome:
        outcome = CheckOutcome(
            check_id=item_id,
            description=description,
            category="out_of_scope",
            status="OUT_OF_SCOPE",
            detail=rationale,
        )
        self.outcomes.append(outcome)
        return outcome

    def derive_verdict(
        self,
        *,
        findings: dict[str, list[dict[str, Any]]],
        approved_scope_when_go: str,
        approved_routes: list[str],
        go_summary: str,
    ) -> tuple[dict[str, Any], int]:
        if any(r != "Standard" for r in approved_routes):
            raise ValueError(
                f"F01 contract violation: P1.1/P2 summarizers may only approve ['Standard'], got {approved_routes!r}"
            )
        critical = findings.get("critical") or []
        major = findings.get("major") or []
        minor = findings.get("minor") or []

        required = [c for c in self.outcomes if c.category == "required"]
        failed = [c for c in required if c.status == "FAIL"]
        indeterminate = [c for c in required if c.status in ("INDETERMINATE", "UNEXECUTED")]
        passed = [c for c in required if c.status == "PASS"]
        unexecuted_scoped = [c for c in self.outcomes if c.category == "unexecuted_scoped"]
        out_of_scope = [c for c in self.outcomes if c.category == "out_of_scope"]

        blocking_findings = [f.get("id", "<unnamed>") for f in [*critical, *major]]

        if failed or blocking_findings:
            overall = "NO-GO"
            exit_code = EXIT_NO_GO
            reasons = [f"{c.check_id}: {c.detail}" for c in failed]
            if blocking_findings:
                reasons.append(f"blocking findings present: {', '.join(blocking_findings)}")
            summary = (
                f"必須監査項目の失敗または重大所見により NO-GO"
                f"（失敗 {len(failed)} 件・重大所見 {len(blocking_findings)} 件）: "
                + "; ".join(reasons[:5])
            )
            effective_scope = "承認なし（NO-GO）"
            effective_routes: list[str] = []
        elif not required or indeterminate:
            overall = "INDETERMINATE"
            exit_code = EXIT_INDETERMINATE
            reasons = [f"{c.check_id} ({c.status}): {c.detail}" for c in indeterminate]
            if not required:
                reasons.append("no required checks were registered")
            summary = (
                f"必須監査項目の証拠欠損・型不正・未実施により判定不能 INDETERMINATE（{len(indeterminate)} 件）: "
                + "; ".join(reasons[:5])
            )
            effective_scope = "承認なし（INDETERMINATE）"
            effective_routes = []
        else:
            overall = "GO"
            exit_code = EXIT_GO
            summary = go_summary
            effective_scope = approved_scope_when_go
            effective_routes = list(approved_routes)

        verdict_block = {
            "overall": overall,
            "exit_code": exit_code,
            "derived_from_raw_evidence": True,
            "scope": effective_scope,
            "approved_routes": effective_routes,
            "gate_counts": {
                "required_total": len(required),
                "required_passed": len(passed),
                "required_failed": len(failed),
                "required_indeterminate_or_unexecuted": len(indeterminate),
                "unexecuted_scoped_exclusions": len(unexecuted_scoped),
                "out_of_scope_exclusions": len(out_of_scope),
                "critical_findings": len(critical),
                "major_findings": len(major),
                "minor_findings": len(minor),
            },
            "failed_checks": [c.to_dict() for c in failed],
            "indeterminate_checks": [c.to_dict() for c in indeterminate],
            "unexecuted_items": [c.to_dict() for c in unexecuted_scoped],
            "out_of_scope_items": [c.to_dict() for c in out_of_scope],
            "checks": [c.to_dict() for c in required],
            "summary": summary,
        }
        return verdict_block, exit_code


def compare_with_historical_evidence(
    new_evidence: dict[str, Any],
    historical_path: Path,
) -> dict[str, Any]:
    """Compare newly derived verdict & scope against unmodified historical evidence.json."""
    hist_raw = load_strict_json_object(historical_path.read_text(encoding="utf-8"), "historical_evidence.json")
    hist_verdict = require_dict(hist_raw.get("verdict") or {}, "historical_evidence.verdict")
    new_verdict = new_evidence["verdict"]
    return {
        "historical_evidence_path": str(historical_path),
        "historical_evidence_sha256": sha256_path(historical_path),
        "historical_overall": hist_verdict.get("overall"),
        "historical_scope": hist_verdict.get("scope"),
        "historical_was_derived": bool(hist_verdict.get("derived_from_raw_evidence", False)),
        "new_overall": new_verdict["overall"],
        "new_exit_code": new_verdict["exit_code"],
        "new_scope": new_verdict["scope"],
        "new_approved_routes": new_verdict["approved_routes"],
        "overall_matches_historical": hist_verdict.get("overall") == new_verdict["overall"],
        "gate_counts": new_verdict["gate_counts"],
    }
