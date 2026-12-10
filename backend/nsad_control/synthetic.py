"""Deterministic synthetic plant used by the demo scenarios.

This module simulates *equipment telemetry*.  It contains no anomaly detection
mathematics and nothing derived from NSAD.  Every departure a scenario shows is
a property of the simulated plant (documented in ``docs/demo_scenarios.md``);
the NSAD engine observes the resulting data with its fitted defaults.

The plant is a pump train with one commanded load level.  A row is one sample
taken every ``SAMPLING_INTERVAL`` seconds.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

SAMPLING_INTERVAL = 1.0
#: Synthetic acquisition epoch: 2026-01-01T00:00:00Z.  Synthetic timestamps are
#: offsets from this instant and never come from the wall clock.
SYNTHETIC_T0 = 1_767_225_600.0

FEATURE_NAMES = (
    "flow",
    "pressure",
    "temperature",
    "vibration",
    "motor_current",
    "energy_counter",
)
FEATURE_UNITS = {
    "flow": "m3/h",
    "pressure": "kPa",
    "temperature": "degC",
    "vibration": "mm/s",
    "motor_current": "A",
    "energy_counter": "kWh",
}
#: Units of the values supplied to the engine after causal rate conversion.
ENGINE_FEATURE_UNITS = dict(FEATURE_UNITS, energy_counter="kW")
FEATURE_KINDS = {
    "flow": "instantaneous",
    "pressure": "instantaneous",
    "temperature": "instantaneous",
    "vibration": "instantaneous",
    "motor_current": "instantaneous",
    "energy_counter": "counter",
}
#: One hour, so that the kWh counter becomes a kW rate.
RATE_TIME_UNIT = 3600.0

TAG_LOW = "LOAD_LOW"
TAG_MID = "LOAD_MID"
TAG_HIGH = "LOAD_HIGH"
#: A command the reference never contains.  Phase 2 must answer HOLD.
TAG_UNSEEN = "MAINT_PURGE"
SUPPORTED_TAGS = (TAG_HIGH, TAG_LOW, TAG_MID)
LOAD_FRACTION = {TAG_LOW: 0.35, TAG_MID: 0.60, TAG_HIGH: 0.90, TAG_UNSEEN: 0.15}


@dataclass(frozen=True)
class Fault:
    """A physical change of the simulated plant over ``[start, end)`` rows."""

    kind: str
    start: int
    end: int
    magnitude: float = 1.0


@dataclass
class PlantTrace:
    """Raw telemetry of one simulated run, before any preprocessing."""

    values: np.ndarray            # (n, d) raw sensor values, counter still cumulative
    tags: list[str]               # commanded load tag per row
    frame_ids: np.ndarray         # (n,) equipment frame identifiers
    timestamps: np.ndarray        # (n,) acquisition time, seconds
    faults: tuple[Fault, ...] = field(default_factory=tuple)

    def __len__(self) -> int:
        return len(self.frame_ids)


def _first_order(target: np.ndarray, tau: float, start: float) -> np.ndarray:
    """Causal first-order response of time constant ``tau`` rows to ``target``."""
    alpha = 1.0 - np.exp(-1.0 / tau)
    out = np.empty_like(target)
    level = start
    for i, value in enumerate(target):
        level += alpha * (value - level)
        out[i] = level
    return out


def _ar1(rng: np.random.Generator, n: int, rho: float) -> np.ndarray:
    """Unit-variance AR(1) sequence."""
    shocks = rng.normal(size=n) * np.sqrt(1.0 - rho * rho)
    out = np.empty(n)
    level = rng.normal()
    for i in range(n):
        level = rho * level + shocks[i]
        out[i] = level
    return out


def simulate(
    tags: list[str],
    *,
    seed: int,
    faults: tuple[Fault, ...] = (),
    first_frame_id: int = 0,
    t0: float = SYNTHETIC_T0,
) -> PlantTrace:
    """Simulate the plant for one commanded tag per row."""
    n = len(tags)
    rng = np.random.default_rng(seed)
    command = np.array([LOAD_FRACTION[tag] for tag in tags], dtype=float)

    # Actuators follow the command quickly; the casing temperature follows slowly.
    load = _first_order(command, tau=2.0, start=command[0])
    thermal = _first_order(command, tau=20.0, start=command[0])

    hydraulic = _ar1(rng, n, 0.80)     # shared hydraulic fluctuation
    ambient = _ar1(rng, n, 0.95)       # slow ambient disturbance
    white = rng.normal(size=(n, 6))

    pressure_coupling = np.ones(n)     # gain of pressure on the hydraulic fluctuation
    vibration_scale = np.ones(n)
    temperature_bias = np.zeros(n)
    flow_bias = np.zeros(n)
    for fault in faults:
        rows = slice(max(0, fault.start), min(n, fault.end))
        span = np.arange(rows.start, rows.stop) - fault.start
        if fault.kind == "coupling_break":
            # A partial blockage: pressure now moves against the flow fluctuation.
            pressure_coupling[rows] = -fault.magnitude
        elif fault.kind == "vibration_growth":
            vibration_scale[rows] = 1.0 + fault.magnitude
        elif fault.kind == "temperature_drift":
            temperature_bias[rows] = fault.magnitude * span
        elif fault.kind == "flow_step":
            flow_bias[rows] = fault.magnitude
        else:
            raise ValueError(f"unknown fault kind {fault.kind!r}")

    flow = 120.0 * load + 1.6 * hydraulic + 0.5 * white[:, 0] + flow_bias
    pressure = 300.0 + 180.0 * load**2 + 3.0 * pressure_coupling * hydraulic + 0.9 * white[:, 1]
    temperature = 45.0 + 25.0 * thermal + 0.6 * ambient + 0.15 * white[:, 2] + temperature_bias
    vibration = 1.2 + 2.0 * load + 0.08 * vibration_scale * white[:, 3]
    current = 20.0 + 60.0 * load + 0.7 * hydraulic + 0.3 * white[:, 4]
    power_kw = 15.0 + 75.0 * load + 0.9 * hydraulic + 0.4 * white[:, 5]
    energy = 1000.0 + np.cumsum(power_kw * SAMPLING_INTERVAL / RATE_TIME_UNIT)

    values = np.column_stack((flow, pressure, temperature, vibration, current, energy))
    frame_ids = first_frame_id + np.arange(n, dtype=np.int64)
    timestamps = t0 + frame_ids.astype(float) * SAMPLING_INTERVAL
    return PlantTrace(values=values, tags=list(tags), frame_ids=frame_ids,
                      timestamps=timestamps, faults=tuple(faults))


def tag_schedule(blocks: list[tuple[str, int]]) -> list[str]:
    """Expand ``[(tag, rows), ...]`` into one tag per row."""
    tags: list[str] = []
    for tag, rows in blocks:
        tags.extend([tag] * rows)
    return tags


#: Seed and schedule of the normal reference period.  The reference is one
#: contiguous healthy run that visits each supported command several times.
REFERENCE_SEED = 20_261_210
REFERENCE_BLOCKS = [
    (TAG_MID, 300), (TAG_HIGH, 300), (TAG_MID, 200), (TAG_LOW, 300),
    (TAG_MID, 200), (TAG_HIGH, 300), (TAG_LOW, 300), (TAG_MID, 300),
    (TAG_HIGH, 300), (TAG_MID, 200), (TAG_LOW, 300), (TAG_MID, 201),
]


def reference_trace() -> PlantTrace:
    """The healthy commissioning run from which both references are fitted."""
    # Acquired one day before the monitored runs (earlier timestamps); it is a
    # separate stream and is only ever used to fit the frozen references.
    tags = tag_schedule(REFERENCE_BLOCKS)
    return simulate(tags, seed=REFERENCE_SEED, first_frame_id=0,
                    t0=SYNTHETIC_T0 - len(tags) * SAMPLING_INTERVAL - 86_400.0)
