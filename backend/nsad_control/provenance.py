"""Provenance of the installed NSAD wheel.

The source commit is a deployment declaration (``deploy/nsad_pin.json``); a
wheel does not carry its git commit.  What can be *verified* locally is that the
installed distribution came from the wheel whose SHA-256 is pinned, and that the
installed files still match the hashes recorded by that wheel.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import json
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIN_PATH = REPO_ROOT / "deploy" / "nsad_pin.json"
DISTRIBUTION = "lambda3-detector"


def _installed_wheel_sha256(dist: importlib.metadata.Distribution) -> str | None:
    """SHA-256 of the wheel archive, as recorded by the installer (PEP 610)."""
    raw = dist.read_text("direct_url.json")
    if not raw:
        return None
    info = json.loads(raw).get("archive_info", {})
    hashes = info.get("hashes") or {}
    if "sha256" in hashes:
        return hashes["sha256"]
    legacy = info.get("hash", "")
    return legacy.split("=", 1)[1] if legacy.startswith("sha256=") else None


def _verify_record(dist: importlib.metadata.Distribution) -> dict:
    """Re-hash every installed file that the wheel's RECORD lists with a hash."""
    checked = mismatched = missing = 0
    for entry in dist.files or []:
        if entry.hash is None or entry.hash.mode != "sha256":
            continue
        path = Path(dist.locate_file(entry))
        if not path.is_file():
            missing += 1
            continue
        digest = base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest()).rstrip(b"=")
        checked += 1
        if digest.decode() != entry.hash.value:
            mismatched += 1
    return {"files_checked": checked, "files_mismatched": mismatched, "files_missing": missing,
            "verified": checked > 0 and mismatched == 0 and missing == 0}


@lru_cache(maxsize=1)
def nsad_provenance() -> dict:
    """Pin, installed-wheel hash and the result of comparing the two (cached for display)."""
    return _measure()


def runtime_provenance() -> dict:
    """Measure provenance afresh and refresh the cached value.

    Used before an engine is started or restored, so that a change to the
    installed files after the process started is still caught.
    """
    nsad_provenance.cache_clear()
    return nsad_provenance()


class ProvenanceRefused(RuntimeError):
    """The installed NSAD is not the verified, pinned wheel; no engine may run on it."""

    def __init__(self, provenance: dict) -> None:
        self.provenance = provenance
        record = provenance.get("installed_files") or {}
        super().__init__(
            f"NSAD provenance is {provenance['status']} (wheel matches pin: "
            f"{provenance.get('wheel_sha256_matches_pin')}, RECORD verified: {record.get('verified')}, "
            f"mismatched {record.get('files_mismatched')}, missing {record.get('files_missing')}); "
            "starting or restoring an engine is refused")


def require_verified_provenance() -> dict:
    provenance = runtime_provenance()
    if provenance["status"] != "VERIFIED":
        raise ProvenanceRefused(provenance)
    return provenance


def _measure() -> dict:
    pin = json.loads(PIN_PATH.read_text(encoding="utf-8")) if PIN_PATH.is_file() else None
    try:
        dist = importlib.metadata.distribution(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        return {"installed": False, "pin": pin, "wheel_sha256_matches_pin": False,
                "status": "NSAD_NOT_INSTALLED"}
    installed_sha = _installed_wheel_sha256(dist)
    record = _verify_record(dist)
    matches = bool(pin and installed_sha and installed_sha == pin.get("wheel_sha256"))
    if matches and record["verified"]:
        status = "VERIFIED"
    elif installed_sha is None:
        status = "WHEEL_HASH_NOT_RECORDED"
    elif not matches:
        status = "WHEEL_HASH_DIFFERS_FROM_PIN"
    else:
        status = "INSTALLED_FILES_DIFFER_FROM_RECORD"
    return {
        "installed": True,
        "distribution": DISTRIBUTION,
        "version": dist.version,
        "installed_wheel_sha256": installed_sha,
        "pin": pin,
        "wheel_sha256_matches_pin": matches,
        "installed_files": record,
        # The commit is declared by the pin and bound to the verified wheel hash.
        "source_commit": pin.get("source_commit") if pin else None,
        "source_commit_basis": "declared by deploy/nsad_pin.json and bound to the wheel SHA-256",
        "status": status,
    }
