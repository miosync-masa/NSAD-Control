import json
import math

import numpy as np
import pytest

from nsad_control.jsonsafe import clean, dumps, number
from nsad_control.provenance import nsad_provenance


def test_non_finite_values_become_null():
    payload = {"a": float("nan"), "b": np.float64("inf"), "c": np.array([1.0, np.nan]), "d": np.int64(3)}
    assert clean(payload) == {"a": None, "b": None, "c": [1.0, None], "d": 3}
    assert number(math.nan) is None
    assert json.loads(dumps(clean(payload))) == {"a": None, "b": None, "c": [1.0, None], "d": 3}


def test_a_stray_nan_is_an_error_not_output():
    """Records are cleaned when they are built; a NaN that slipped through must fail loudly."""
    with pytest.raises(ValueError):
        dumps({"x": [float("nan")]})


def test_installed_nsad_matches_the_pin():
    report = nsad_provenance()
    if report["status"] == "NSAD_NOT_INSTALLED":  # pragma: no cover - environment problem
        pytest.fail("NSAD is not installed")
    assert report["status"] == "VERIFIED", report
    assert report["pin"]["source_commit"] == "cc892877e63a3080b7bddf575c0b965f155cbbb3"
