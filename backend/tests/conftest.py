from __future__ import annotations

import copy

import pytest

from nsad_control.jsonsafe import dumps

VOLATILE = ("returned_wall_utc", "latency_ms")


def canonical(record: dict) -> str:
    """A record without the wall-clock fields that legitimately differ between runs."""
    record = copy.deepcopy(record)
    for key in VOLATILE:
        record.pop(key, None)
    return dumps(record)


@pytest.fixture()
def storage(tmp_path):
    return tmp_path / "var"
