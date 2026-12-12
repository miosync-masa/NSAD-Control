#!/usr/bin/env python3
"""Shared independent audit gate evaluator and verdict derivation engine.

Contract:
- Never hardcodes an overall ``GO`` verdict or ``0`` exit code.
- Evaluates every mandatory audit check against typed raw JSON evidence.
- Distinguishes:
    * ``PASS``: mandatory check verified against typed raw evidence.
    * ``FAIL``: mandatory assertion failed, cross-evidence contradiction found,
      or ``critical``/``major`` finding recorded -> overall ``NO-GO`` (exit 1).
    * ``INDETERMINATE``: missing raw file, malformed JSON, missing field,
      invalid value type (e.g. ``bool`` vs ``int``), or required item unexecuted
      -> overall ``INDETERMINATE`` (exit 2 unless another check is ``FAIL``).
    * ``UNEXECUTED``: item belonging to the broader route/environment matrix
      that was not executed in this audit run; excluded from ``approved_scope``
      (and causes ``INDETERMINATE`` if promoted to required via CLI flags).
    * ``OUT_OF_SCOPE``: item explicitly outside the phase/PR specification,
      kept separate from ``UNEXECUTED`` items.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EXPECTED_WHEEL_SHA256 = "df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0"
EXPECTED_NSAD_SOURCE_COMMIT = "cc892877e63a3080b7bddf575c0b965f155cbbb3"
EXPECTED_WHEEL_FILES_COUNT = 84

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


def is_strict_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(float(value))


def sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_dict(value: Any, label: str, *, non_empty: bool = False) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EvidenceSchemaError(f"{label}: expected JSON object (dict), got {type(value).__name__}")
    if non_empty and not value:
        raise EvidenceSchemaError(f"{label}: expected non-empty JSON object")
    return value


def require_list(value: Any, label: str, *, non_empty: bool = False) -> list[Any]:
    if not isinstance(value, list):
        raise EvidenceSchemaError(f"{label}: expected JSON array (list), got {type(value).__name__}")
    if non_empty and not value:
        raise EvidenceSchemaError(f"{label}: expected non-empty JSON array")
    return value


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


def require_number(value: Any, label: str) -> float:
    if not is_strict_number(value):
        raise EvidenceSchemaError(f"{label}: expected finite number, got {type(value).__name__} ({value!r})")
    return float(value)


def require_str(value: Any, label: str, *, non_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise EvidenceSchemaError(f"{label}: expected str, got {type(value).__name__}")
    if non_empty and not value.strip():
        raise EvidenceSchemaError(f"{label}: expected non-empty str")
    return value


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
    if not cond:
        raise EvidenceFailureError(message)


def assert_equal(actual: Any, expected: Any, label: str) -> None:
    if type(actual) is bool or type(expected) is bool:
        if type(actual) is not type(expected) or actual != expected:
            raise EvidenceFailureError(f"{label}: expected {expected!r}, got {actual!r}")
        return
    if actual != expected:
        raise EvidenceFailureError(f"{label}: expected {expected!r}, got {actual!r}")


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
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            msg = f"{tag}: malformed JSON at line {exc.lineno} col {exc.colno} ({exc.msg})"
            self._errors[resolved] = msg
            raise EvidenceSchemaError(msg) from exc
        if not isinstance(parsed, dict):
            msg = f"{tag}: top-level JSON value must be an object, got {type(parsed).__name__}"
            self._errors[resolved] = msg
            raise EvidenceSchemaError(msg)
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
    try:
        pin = json.loads(pin_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise EvidenceSchemaError(f"nsad_pin.json malformed JSON: {exc}") from exc
    pin_obj = require_dict(pin, "nsad_pin.json")
    pin_sha = require_str(pin_obj.get("wheel_sha256"), "nsad_pin.json.wheel_sha256")
    pin_commit = require_str(pin_obj.get("source_commit"), "nsad_pin.json.source_commit")
    wheel_name = require_str(pin_obj.get("wheel_filename"), "nsad_pin.json.wheel_filename")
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
    try:
        direct_info = json.loads(direct_url_raw)
    except json.JSONDecodeError as exc:
        raise EvidenceSchemaError(f"{distribution_name}: malformed direct_url.json: {exc}") from exc
    archive_info = require_dict(direct_info, "direct_url.json").get("archive_info") or {}
    hashes = require_dict(archive_info, "direct_url.archive_info").get("hashes") or {}
    installed_sha = hashes.get("sha256")
    if not isinstance(installed_sha, str):
        legacy = archive_info.get("hash", "")
        if isinstance(legacy, str) and legacy.startswith("sha256="):
            installed_sha = legacy.split("=", 1)[1]
    if not isinstance(installed_sha, str) or not installed_sha:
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
    hist_raw = json.loads(historical_path.read_text(encoding="utf-8"))
    hist_verdict = hist_raw.get("verdict") or {}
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
