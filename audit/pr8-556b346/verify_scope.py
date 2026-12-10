"""Verify the fixed wheel, observation, sealing, and scripted-save scope."""

import ast
import hashlib
import json
import subprocess
from pathlib import Path

BASE = "fcccdb22c8ea959ad442d290da02fc57f86ff915"
UNCHANGED = (
    "vendor/nsad",
    "scripts/build_nsad_wheel.py",
    "scripts/install_nsad_wheel.py",
    "backend/requirements.lock",
    "backend/requirements-dev.lock",
    "backend/nsad_control/checkpoints.py",
    "backend/nsad_control/observer.py",
    "backend/nsad_control/deployment.py",
    "backend/nsad_control/scenarios.py",
)
WHEEL_SHA256 = "df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0"


def session_class(source):
    module = ast.parse(source)
    return next(
        node
        for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "Session"
    )


def main():
    subprocess.run(
        ["git", "diff", "--exit-code", BASE, "HEAD", "--", *UNCHANGED], check=True
    )
    path = Path("backend/nsad_control/session.py")
    old = subprocess.check_output(
        ["git", "show", f"{BASE}:{path.as_posix()}"], text=True
    )
    current = path.read_text()
    assert ast.dump(session_class(old)) == ast.dump(session_class(current))
    (wheel,) = Path("vendor/nsad").glob("*.whl")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    assert digest == WHEEL_SHA256
    print(
        json.dumps(
            {
                "compared_base": BASE,
                "byte_equal_git_paths": UNCHANGED,
                "session_class_ast_equal": True,
                "wheel_sha256": digest,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
