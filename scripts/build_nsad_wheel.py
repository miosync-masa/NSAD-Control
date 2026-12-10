#!/usr/bin/env python3
"""Build the NSAD wheel from the pinned, P1-approved source commit.

NSAD-Control never vendors or copies NSAD source code.  This script obtains the
approved NSAD source at the commit pinned in ``deploy/nsad_pin.json``, builds a
wheel with pinned build tooling and a fixed ``SOURCE_DATE_EPOCH`` so that the
result is byte-reproducible, and checks the wheel SHA-256 against the pin.

Usage:
    python scripts/build_nsad_wheel.py                  # clone from the pinned repository URL
    python scripts/build_nsad_wheel.py --source /path   # use an existing local clone (read-only)
    python scripts/build_nsad_wheel.py --write-pin      # record the SHA-256 of the built wheel

The wheel is written to ``vendor/nsad/`` (git-ignored).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN_PATH = ROOT / "deploy" / "nsad_pin.json"
OUT_DIR = ROOT / "vendor" / "nsad"
BUILD_REQUIREMENTS = ROOT / "deploy" / "wheel-build-requirements.txt"


def run(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, env=env, check=True, text=True, capture_output=True)
    return result.stdout.strip()


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def export_source(pin: dict, source: Path | None, workdir: Path) -> tuple[Path, int]:
    """Materialise the pinned commit as a plain tree and return it with the commit time."""
    commit = pin["source_commit"]
    if source is None:
        clone = workdir / "clone"
        run("git", "init", "-q", str(clone))
        run("git", "-C", str(clone), "remote", "add", "origin", pin["source_repository"])
        run("git", "-C", str(clone), "fetch", "-q", "--depth", "1", "origin", commit)
        source = clone
    resolved = run("git", "-C", str(source), "rev-parse", f"{commit}^{{commit}}")
    if resolved != commit:
        raise SystemExit(f"pinned commit {commit} resolved to {resolved}")
    commit_time = int(run("git", "-C", str(source), "log", "-1", "--format=%ct", commit))
    tree = workdir / "tree"
    tree.mkdir()
    archive = workdir / "source.tar"
    run("git", "-C", str(source), "archive", "--format=tar", "-o", str(archive), commit)
    with tarfile.open(archive) as handle:
        handle.extractall(tree, filter=_normalised_member)
    return tree, commit_time


def _normalised_member(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
    """Extract with fixed ownership and modes so that the wheel does not depend on the build user.

    File modes end up in the wheel's zip entries; without this, the result changes with the
    user's umask and with whether tar preserves permissions (root) or not.
    """
    member = tarfile.data_filter(member, path)
    if member is None:
        return None
    executable = member.isfile() and bool(member.mode & 0o111)
    mode = 0o755 if member.isdir() or executable else 0o644
    return member.replace(mode=mode, uid=0, gid=0, uname="", gname="", deep=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, help="existing local NSAD clone containing the pinned commit")
    parser.add_argument("--write-pin", action="store_true", help="record the built wheel SHA-256 in the pin file")
    args = parser.parse_args()

    pin = json.loads(PIN_PATH.read_text(encoding="utf-8"))
    # Files generated during the build (metadata, copies) take their mode from the umask.
    os.umask(0o022)
    with tempfile.TemporaryDirectory(prefix="nsad-wheel-") as tmp:
        workdir = Path(tmp)
        tree, commit_time = export_source(pin, args.source, workdir)
        venv = workdir / "venv"
        run(sys.executable, "-m", "venv", str(venv))
        python = venv / "bin" / "python"
        run(str(python), "-m", "pip", "install", "-q", "--require-hashes", "-r", str(BUILD_REQUIREMENTS))
        env = dict(os.environ, SOURCE_DATE_EPOCH=str(commit_time), PYTHONHASHSEED="0", TZ="UTC", LC_ALL="C")
        dist = workdir / "dist"
        run(str(python), "-m", "build", "--wheel", "--no-isolation", "--outdir", str(dist), str(tree), env=env)
        wheels = sorted(dist.glob("*.whl"))
        if len(wheels) != 1:
            raise SystemExit(f"expected exactly one wheel, found {wheels}")
        wheel = wheels[0]
        digest = sha256_of(wheel)
        if wheel.name != pin["wheel_filename"]:
            raise SystemExit(f"wheel name {wheel.name} != pinned {pin['wheel_filename']}")
        if args.write_pin:
            pin["wheel_sha256"] = digest
            PIN_PATH.write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
        elif pin.get("wheel_sha256") != digest:
            raise SystemExit(
                f"built wheel SHA-256 {digest} does not match the pin {pin.get('wheel_sha256')}"
            )
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        target = OUT_DIR / wheel.name
        shutil.copyfile(wheel, target)
    print(json.dumps({"wheel": str(target.relative_to(ROOT)), "sha256": digest,
                      "source_commit": pin["source_commit"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
