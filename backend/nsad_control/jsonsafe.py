"""Strict JSON conversion.

Non-finite numbers become ``null``.  The meaning of a ``null`` (unobservable,
held, not evaluated, not provided) is always carried by a status field next to
it; a missing number is never replaced by zero.
"""
from __future__ import annotations

import dataclasses
import json
import math
from typing import Any

import numpy as np


def number(value: Any) -> float | None:
    """A finite float, or ``None`` when the engine reported NaN or infinity."""
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def integer(value: Any, *, missing: int | None = -1) -> int | None:
    """An integer, or ``None`` for the engine's "not assigned" sentinel."""
    if value is None:
        return None
    value = int(value)
    return None if missing is not None and value == missing else value


def clean(value: Any) -> Any:
    """Recursively convert engine objects into strict-JSON values."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return number(value)
    if isinstance(value, np.ndarray):
        return clean(value.tolist())
    if isinstance(value, dict):
        return {str(key): clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [clean(item) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: clean(getattr(value, f.name)) for f in dataclasses.fields(value)}
    return str(value)


def dumps(value: Any) -> str:
    """Serialise with ``allow_nan=False`` so that a stray NaN is an error, not output."""
    return json.dumps(value, allow_nan=False, separators=(",", ":"), ensure_ascii=False)
