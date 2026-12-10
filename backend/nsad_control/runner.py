"""Asynchronous playback around a :class:`Session`.

Playback speed only decides *when* the next source rows are handed to the
session; it never changes a timestamp or an observation.  Engine work runs on a
single worker thread, so input order and state have exactly one owner.  Clients
read the timeline by cursor: a slow or reconnecting client lags, but no frame is
skipped or processed twice because of it.
"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from . import __version__
from .observer import ENGINES
from .provenance import nsad_provenance
from .scenarios import DEFAULT_SCENARIO, SCENARIOS
from .session import Session, list_checkpoints, utc_now

SPEEDS = (1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0)
#: ``0`` means "as fast as the engine computes".
SPEED_MAX = 0.0
_BATCH_ROWS = 32


class Runner:
    def __init__(self, storage: Path) -> None:
        self.storage = storage
        self.session: Session | None = None
        self.lock = asyncio.Lock()
        self.changed = asyncio.Condition()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nsad-engine")
        self.playing = False
        self.speed = 8.0
        self.boot_id = uuid.uuid4().hex
        self.started_utc = utc_now()
        self.version = 0
        self.integrity: dict | None = None
        self.meta: dict | None = None
        self.summaries: dict | None = None
        self.memory: dict | None = None
        self._latency = {name: deque(maxlen=4000) for name in ENGINES}
        self._rate_window: deque[tuple[float, int]] = deque(maxlen=64)
        self._summary_time = 0.0
        self._task: asyncio.Task | None = None
        self.checkpoints = list_checkpoints(storage)
        self._checkpoint_events = 0

    # ------------------------------------------------------------------ helpers
    async def run_sync(self, fn: Callable, *args: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self.executor, fn, *args)

    async def touch(self) -> None:
        self.version += 1
        async with self.changed:
            self.changed.notify_all()

    async def wait_change(self, seen: int, timeout: float) -> None:
        if self.version != seen:
            return
        try:
            async with self.changed:
                await asyncio.wait_for(self.changed.wait_for(lambda: self.version != seen), timeout)
        except TimeoutError:
            pass

    def _refresh_static(self) -> None:
        """Fingerprints, routes and boundaries: fixed until the engines are rebuilt."""
        assert self.session is not None
        self.integrity = self.session.host.integrity()
        self.meta = dict(self.session.meta(), integrity=self.integrity)
        self._refresh_summaries()

    def _refresh_summaries(self) -> None:
        assert self.session is not None
        self.summaries = self.session.host.summaries()
        self.memory = {name: self.summaries[name]["state_memory_bytes"] for name in ENGINES}
        self._summary_time = time.monotonic()

    def _refresh_checkpoints(self) -> None:
        self.checkpoints = list_checkpoints(self.storage)
        if self.session is not None:
            self._checkpoint_events = sum(
                1 for entry in self.session.control_log if entry["type"] == "checkpoint_saved")

    def _clear_measurements(self) -> None:
        for series in self._latency.values():
            series.clear()
        self._rate_window.clear()

    # ----------------------------------------------------------------- commands
    async def start_session(self, scenario_id: str) -> dict:
        if scenario_id not in SCENARIOS:
            raise KeyError(scenario_id)
        async with self.lock:
            self.playing = False
            self.session = await self.run_sync(Session.start, scenario_id, self.storage)
            self._clear_measurements()
            await self.run_sync(self._refresh_static)
            self._refresh_checkpoints()
        await self.touch()
        return self.status()

    async def restore(self, checkpoint_id: str) -> dict:
        async with self.lock:
            self.playing = False
            self.session = await self.run_sync(Session.restore, checkpoint_id, self.storage)
            self._clear_measurements()
            await self.run_sync(self._refresh_static)
            self._refresh_checkpoints()
        await self.touch()
        return self.status()

    def _require(self) -> Session:
        if self.session is None:
            raise LookupError("no active session")
        return self.session

    async def play(self, speed: float | None = None) -> dict:
        session = self._require()
        if speed is not None:
            self._set_speed(speed)
        async with self.lock:
            if not session.finished:
                self.playing = True
                session.log_control("playback", action="play", speed=self.speed)
        await self.touch()
        return self.status()

    async def pause(self) -> dict:
        session = self._require()
        self.playing = False
        async with self.lock:
            session.log_control("playback", action="pause")
            await self.run_sync(self._refresh_summaries)
        await self.touch()
        return self.status()

    def _set_speed(self, speed: float) -> None:
        speed = float(speed)
        if speed != SPEED_MAX and speed not in SPEEDS:
            raise ValueError(f"speed must be one of {SPEEDS} or {SPEED_MAX} for maximum")
        self.speed = speed

    async def set_speed(self, speed: float) -> dict:
        session = self._require()
        self._set_speed(speed)
        async with self.lock:
            session.log_control("playback", action="speed", speed=self.speed)
        self._rate_window.clear()
        await self.touch()
        return self.status()

    async def seek(self, row: int) -> dict:
        session = self._require()
        async with self.lock:
            self.playing = False
            result = await self.run_sync(session.seek, row)
            self._clear_measurements()
            await self.run_sync(self._refresh_static)
        await self.touch()
        return dict(self.status(), seek=result)

    async def set_comm_loss(self, active: bool) -> dict:
        session = self._require()
        async with self.lock:
            session.set_comm_loss(bool(active))
        await self.touch()
        return self.status()

    async def save_checkpoint(self) -> dict:
        session = self._require()
        async with self.lock:
            manifest = await self.run_sync(session.save_checkpoint, "manual")
            self._refresh_checkpoints()
        await self.touch()
        return manifest

    # --------------------------------------------------------------------- pump
    def start_pump(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._pump())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self.executor.shutdown(wait=True)

    async def _pump(self) -> None:
        credit = 0.0
        last = time.monotonic()
        while True:
            maximum = self.playing and self.speed == SPEED_MAX
            await asyncio.sleep(0.001 if maximum else 0.02)
            now = time.monotonic()
            elapsed, last = now - last, now
            session = self.session
            if session is None or not self.playing:
                credit = 0.0
                continue
            if session.finished:
                self.playing = False
                await self.touch()
                continue
            if maximum:
                count = _BATCH_ROWS
            else:
                credit = min(credit + elapsed * self.speed / session.deployment.sampling_interval,
                             float(4 * _BATCH_ROWS))
                count = min(int(credit), _BATCH_ROWS)
                credit -= count
            if count <= 0:
                continue
            async with self.lock:
                if self.session is not session or not self.playing:
                    continue
                produced = await self.run_sync(session.advance, count)
                for record in produced:
                    if record["kind"] == "frame":
                        for name in ENGINES:
                            self._latency[name].append(record["latency_ms"][name])
                self._rate_window.append((time.monotonic(), len(produced)))
                if time.monotonic() - self._summary_time > 1.0 or session.finished:
                    await self.run_sync(self._refresh_summaries)
                saved = sum(1 for entry in session.control_log if entry["type"] == "checkpoint_saved")
                if saved != self._checkpoint_events:
                    self._refresh_checkpoints()
            await self.touch()

    # ------------------------------------------------------------------- status
    def _latency_stats(self) -> dict:
        stats = {}
        for name, series in self._latency.items():
            if series:
                values = np.fromiter(series, dtype=float)
                stats[name] = {"frames": int(values.size), "median": round(float(np.median(values)), 4),
                               "p99": round(float(np.percentile(values, 99)), 4),
                               "max": round(float(values.max()), 4)}
            else:
                stats[name] = None
        return stats

    def _effective_rate(self) -> float | None:
        if len(self._rate_window) < 2 or not self.playing:
            return None
        span = self._rate_window[-1][0] - self._rate_window[0][0]
        rows = sum(n for _, n in list(self._rate_window)[1:])
        return round(rows / span, 2) if span > 0 else None

    def server_info(self) -> dict:
        return {
            "name": "NSAD-Control",
            "version": __version__,
            "mode": "DEMO_SHADOW",
            "control_outputs": "none",
            "boot_id": self.boot_id,
            "pid": os.getpid(),
            "process_started_utc": self.started_utc,
            "restart_allowed": restart_allowed(),
        }

    def status(self) -> dict:
        session = self.session
        return {
            "server": self.server_info(),
            "playback": {"playing": self.playing, "speed": self.speed,
                         "effective_rows_per_second": self._effective_rate(),
                         "speeds": list(SPEEDS), "speed_max": SPEED_MAX},
            "session": None if session is None else session.describe(),
            "performance": {"latency_ms": self._latency_stats(), "state_memory_bytes": self.memory},
            "summaries": self.summaries if session is not None else None,
            "checkpoints": self.checkpoints,
        }

    def system(self) -> dict:
        return {
            "server": self.server_info(),
            "nsad": nsad_provenance(),
            "scenarios": [scenario.describe() for scenario in SCENARIOS.values()],
            "default_scenario": DEFAULT_SCENARIO,
        }


def restart_allowed() -> bool:
    return os.environ.get("NSAD_CONTROL_ALLOW_RESTART", "1") != "0"
