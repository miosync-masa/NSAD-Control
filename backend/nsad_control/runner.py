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
from copy import deepcopy
from pathlib import Path
from typing import Any

import numpy as np

from . import __version__
from .checkpoints import ensure_seal_key, remove_stale_staging
from .observer import ENGINES
from .provenance import nsad_provenance, require_verified_provenance
from .scenarios import DEFAULT_SCENARIO, SCENARIOS
from .session import RevisionCounter, Session, list_checkpoints, utc_now

SPEEDS = (1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0)
#: ``0`` means "as fast as the engine computes".
SPEED_MAX = 0.0
_BATCH_ROWS = 32


class StaleTarget(LookupError):
    """A command named a session (or revision) that is no longer the active one."""


class Runner:
    def __init__(self, storage: Path) -> None:
        self.storage = storage
        self.session: Session | None = None
        # Start-up reads the storage root first.  Directory creation, temporary
        # cleanup and seal-key preparation/replacement run only after the revision
        # record is confirmed trustworthy; in stop mode storage is strictly read-only.
        self.revisions = RevisionCounter(storage)
        self.seal_key_replaced: str | None = None
        if self.revisions.healthy and self.revisions.cleanup_temporaries():
            storage.mkdir(parents=True, exist_ok=True)
            remove_stale_staging(storage / "checkpoints")
            _, self.seal_key_replaced = ensure_seal_key(storage)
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
        #: Session view published at the end of every locked mutation, so that a
        #: reader never sees a position in the middle of a command.
        self._published: dict | None = None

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
    def _install(self, session: Session) -> None:
        """Make ``session`` the active one.  Called with the lock held, after acceptance."""
        session.bind_revisions(self.revisions)
        self.playing = False
        self.session = session
        self._clear_measurements()

    async def start_session(self, scenario_id: str) -> dict:
        if scenario_id not in SCENARIOS:
            raise KeyError(scenario_id)
        async with self.lock:
            self.revisions.require_healthy()
            # Refused before anything changes: the running session stays as it is.
            await self.run_sync(require_verified_provenance)
            session = await self.run_sync(Session.start, scenario_id, self.storage)
            self._install(session)
            await self.run_sync(self._refresh_static)
            self._refresh_checkpoints()
            self._publish()
            result = self.status()
        await self.touch()
        return result

    async def restore(self, checkpoint_id: str) -> dict:
        async with self.lock:
            self.revisions.require_healthy()
            # Acceptance (provenance, members, positions) runs before the swap; a
            # refusal raises here and leaves the running session untouched.
            await self.run_sync(require_verified_provenance)
            session = await self.run_sync(Session.restore, checkpoint_id, self.storage)
            self._install(session)
            await self.run_sync(self._refresh_static)
            self._refresh_checkpoints()
            self._publish()
            result = self.status()
        await self.touch()
        return result

    def _target(self, expected: str | None, expected_rev: int | None = None) -> Session:
        """The active session, resolved with the lock held.

        ``expected`` is the session the client is looking at and ``expected_rev``
        the timeline revision it shows; a command aimed at a session that has
        since been replaced, or at an older revision of the same session (the
        timeline was rewound or restored since), is refused instead of being
        applied to what is running now.
        """
        if self.session is None:
            raise LookupError("no active session")
        if expected is not None and expected != self.session.session_id:
            raise StaleTarget(f"session {expected!r} is no longer active (active: {self.session.session_id!r})")
        if expected_rev is not None and expected_rev != self.session.rev:
            raise StaleTarget(f"revision {expected_rev} of session {self.session.session_id!r} is no longer "
                              f"current (current: {self.session.rev})")
        return self.session

    async def play(self, speed: float | None = None, expected: str | None = None,
                   expected_rev: int | None = None) -> dict:
        if speed is not None:
            self._check_speed(speed)
        async with self.lock:
            self.revisions.require_healthy()
            session = self._target(expected, expected_rev)
            if speed is not None:
                self.speed = float(speed)
            if not session.finished:
                self.playing = True
                session.log_control("playback", action="play", speed=self.speed)
            self._publish()
            result = self.status()
        await self.touch()
        return result

    async def pause(self, expected: str | None = None, expected_rev: int | None = None) -> dict:
        async with self.lock:
            self.revisions.require_healthy()
            session = self._target(expected, expected_rev)
            self.playing = False
            session.log_control("playback", action="pause")
            await self.run_sync(self._refresh_summaries)
            self._publish()
            result = self.status()
        await self.touch()
        return result

    @staticmethod
    def _check_speed(speed: float) -> None:
        if float(speed) != SPEED_MAX and float(speed) not in SPEEDS:
            raise ValueError(f"speed must be one of {SPEEDS} or {SPEED_MAX} for maximum")

    async def set_speed(self, speed: float, expected: str | None = None,
                        expected_rev: int | None = None) -> dict:
        self._check_speed(speed)
        async with self.lock:
            self.revisions.require_healthy()
            session = self._target(expected, expected_rev)
            self.speed = float(speed)
            session.log_control("playback", action="speed", speed=self.speed)
            self._rate_window.clear()
            self._publish()
            result = self.status()
        await self.touch()
        return result

    async def seek(self, row: int, expected: str | None = None, expected_rev: int | None = None) -> dict:
        async with self.lock:
            self.revisions.require_healthy()
            session = self._target(expected, expected_rev)
            self.playing = False
            try:
                result = await self.run_sync(session.seek, row)
            except BaseException:
                # Whatever was processed stays visible: the published state follows the timeline.
                self._refresh_checkpoints()
                self._publish()
                raise
            self._clear_measurements()
            await self.run_sync(self._refresh_static)
            self._refresh_checkpoints()
            self._publish()
            status = self.status()
        await self.touch()
        return dict(status, seek=result)

    async def set_comm_loss(self, active: bool, expected: str | None = None,
                            expected_rev: int | None = None) -> dict:
        async with self.lock:
            self.revisions.require_healthy()
            session = self._target(expected, expected_rev)
            session.set_comm_loss(bool(active))
            self._publish()
            result = self.status()
        await self.touch()
        return result

    async def save_checkpoint(self, expected: str | None = None, expected_rev: int | None = None) -> dict:
        async with self.lock:
            self.revisions.require_healthy()
            session = self._target(expected, expected_rev)
            try:
                manifest = await self.run_sync(session.save_checkpoint, "manual")
            finally:
                self._refresh_checkpoints()
                self._publish()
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
                async with self.lock:
                    if self.session is session:
                        self.playing = False
                        self._publish()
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
            halted_unhealthy = False
            async with self.lock:
                if self.session is not session or not self.playing:
                    continue
                if not self.revisions.healthy:
                    self.playing = False
                    session.log_control("playback_stopped", reason=str(self.revisions.error))
                    self._publish()
                    halted_unhealthy = True
                else:
                    try:
                        produced = await self.run_sync(session.advance, count)
                    except Exception as exc:  # noqa: BLE001 - never let the pump die silently
                        self.playing = False
                        session.log_control("playback_stopped", reason=f"{type(exc).__name__}: {exc}")
                        self._refresh_checkpoints()
                        self._publish()
                        continue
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
                    if session.finished:
                        self.playing = False
                    self._publish()
            await self.touch()
            if halted_unhealthy:
                continue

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

    def _publish(self) -> None:
        """Snapshot the session view.  Call only with the lock held, between commands."""
        session = self.session
        self._published = {
            "playback": {"playing": self.playing, "speed": self.speed},
            # describe() includes live nested tallies that the worker updates in place.
            "session": None if session is None else deepcopy(session.describe()),
            "summaries": self.summaries if session is not None else None,
            "checkpoints": list(self.checkpoints),
            "memory": self.memory,
        }

    def status(self) -> dict:
        """The last published, internally consistent view (never a half-applied command)."""
        published = self._published or {"playback": {"playing": False, "speed": self.speed}, "session": None,
                                         "summaries": None, "checkpoints": list(self.checkpoints),
                                         "memory": None}
        return {
            "server": self.server_info(),
            "revision_state": self.revisions.describe(),
            "playback": {**published["playback"], "effective_rows_per_second": self._effective_rate(),
                         "speeds": list(SPEEDS), "speed_max": SPEED_MAX},
            "session": published["session"],
            "performance": {"latency_ms": self._latency_stats(), "state_memory_bytes": published["memory"]},
            "summaries": published["summaries"],
            "checkpoints": published["checkpoints"],
        }

    def system(self) -> dict:
        return {
            "server": self.server_info(),
            "revision_state": self.revisions.describe(),
            "nsad": nsad_provenance(),
            "scenarios": [scenario.describe() for scenario in SCENARIOS.values()],
            "default_scenario": DEFAULT_SCENARIO,
        }


def restart_allowed() -> bool:
    return os.environ.get("NSAD_CONTROL_ALLOW_RESTART", "1") != "0"
