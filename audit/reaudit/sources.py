"""Verify the previous regression source and identify the four compatibility edits."""

import argparse
import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path

BASE = "a102b11e05c1d615e3d07041467a7640fc89b54d"
AUDIT = "d271efc0d139476f11804276313680c859fc0e6b"
TARGET = "923b475943016efbaa895a1e26f6701afde3edb5"


def git(*args):
    return subprocess.check_output(["git", *args])


def blob(ref, path):
    return git("show", f"{ref}:{path}")


def functions(source):
    return {
        n.name: ast.dump(n, include_attributes=False)
        for n in ast.parse(source).body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    originals = (
        git("ls-tree", "-r", "--name-only", BASE, "backend/tests").decode().splitlines()
    )
    matched = []
    non_test_differences = []
    for filename in originals:
        if not filename.endswith(".py"):
            continue
        original = functions(blob(BASE, filename))
        target = functions(blob(TARGET, filename))
        for name, node in original.items():
            if name.startswith("test_"):
                assert target[name] == node, (filename, name)
                matched.append(filename + "::" + name)
            elif target.get(name) != node:
                non_test_differences.append(filename + "::" + name)
    assert non_test_differences == ["backend/tests/test_api.py::client"]
    byte_equal = [
        "deploy/nsad_pin.json",
        "deploy/wheel-build-requirements.txt",
        "scripts/build_nsad_wheel.py",
        "backend/nsad_control/observer.py",
        "backend/nsad_control/scenarios.py",
        "backend/nsad_control/synthetic.py",
        "backend/requirements.lock",
        "backend/requirements-dev.lock",
        "frontend/package-lock.json",
    ]
    for path in byte_equal:
        assert blob(BASE, path) == blob(TARGET, path), path
    mapping = blob(TARGET, "docs/nsad_field_mapping.md").decode()
    assert "realtime_stage2_flagged" in mapping and "realtime_audit_flagged" in mapping
    ci = blob(TARGET, ".github/workflows/ci.yml").decode()
    for needle in (
        'python-version: "3.13.18"',
        'node-version: "22.24.0"',
        "npm test",
        "--no-build-isolation",
    ):
        assert needle in ci
    assert (
        "setuptools==84.2.1"
        in blob(TARGET, "deploy/control-build-requirements.txt").decode()
    )
    assert "--require-hashes" in blob(TARGET, "scripts/setup.sh").decode()
    compat = {}
    for name in ("operations", "browser"):
        path = f"docs/qa/qa2/harness-compat/{name}.compat.diff"
        changed = blob(TARGET, path).decode()
        assert len(re.findall(r"^@@ ", changed, re.MULTILINE)) == 2
        compat[name] = {
            "hunks": 2,
            "sha256": hashlib.sha256(changed.encode()).hexdigest(),
        }
    output = {
        "original_test_functions_ast_identical": matched,
        "changed_original_support_functions": non_test_differences,
        "byte_equal_paths": byte_equal,
        "field_mapping_and_ci_pins": "PASS",
        "previous_independent_oracle_sha256": hashlib.sha256(
            blob(AUDIT, "audit/mvp/oracle.py")
        ).hexdigest(),
        "compatibility_diffs": compat,
    }
    args.output.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
