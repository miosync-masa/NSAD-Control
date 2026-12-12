"""HTTP and WebSocket interface of NSAD-Control (see ``docs/api_contract.md``)."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .access import DEV_ORIGINS, LocalOnlyMiddleware
from .history import Log
from .jsonsafe import dumps
from .persistence import PersistenceAbortedError, RevisionStateError
from .provenance import REPO_ROOT, ProvenanceRefused
from .replay import catalogue_entries
from .runner import Runner, restart_allowed
from .scenarios import SCENARIOS

FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"
_WS_BATCH = 240
_EVENT_TYPES_EXPORTED = None  # every event type is exported


class StartRequest(BaseModel):
    scenario: str


class Targeted(BaseModel):
    """``session_id`` / ``rev``: the session and timeline revision the client is acting on.

    A command naming a session that is no longer active, or an older revision of
    the active one, is refused (409) and changes nothing.
    """

    session_id: str | None = None
    rev: int | None = None


class PlayRequest(Targeted):
    speed: float | None = None


class SpeedRequest(Targeted):
    speed: float


class SeekRequest(Targeted):
    row: int


class CommLossRequest(Targeted):
    active: bool


def default_storage() -> Path:
    return Path(os.path.abspath(os.environ.get("NSAD_CONTROL_STORAGE", REPO_ROOT / "var")))


def create_app(storage: Path | None = None) -> FastAPI:
    storage = Path(os.path.abspath(storage or default_storage()))
    runner = Runner(storage)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        runner.start_pump()
        yield
        await runner.stop()

    app = FastAPI(title="NSAD-Control", version=runner.server_info()["version"], lifespan=lifespan)
    app.state.runner = runner
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(DEV_ORIGINS),
        allow_methods=["GET", "POST"],
        allow_headers=["content-type"],
    )
    # Outermost: every request and WebSocket passes the local-only boundary first.
    app.add_middleware(LocalOnlyMiddleware)

    def guard(call):
        """Translate domain errors into HTTP errors."""
        async def wrapped(*args, **kwargs):
            try:
                return await call(*args, **kwargs)
            except RevisionStateError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (sqlite3.Error, MemoryError) as exc:
                reason = RevisionStateError("STORAGE_IO_ERROR", f"replay resources unavailable: {exc}")
                runner.playing = False
                runner.revisions.latch_error(reason)
                raise HTTPException(status_code=409, detail=str(reason)) from exc
            except ProvenanceRefused as exc:
                raise HTTPException(status_code=409, detail={
                    "reason": str(exc), "provenance_status": exc.provenance["status"],
                    "installed_files": exc.provenance.get("installed_files"),
                    "wheel_sha256_matches_pin": exc.provenance.get("wheel_sha256_matches_pin")}) from exc
            except LookupError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except PersistenceAbortedError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except (ValueError, FileNotFoundError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        return wrapped

    # ------------------------------------------------------------------- system
    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True, **runner.server_info()}

    @app.get("/api/system")
    async def system() -> dict:
        return runner.system()

    @app.post("/api/system/restart")
    async def restart() -> dict:
        """Replace the backend process.  All in-memory engine state is lost."""
        if not restart_allowed():
            raise HTTPException(status_code=403, detail="restart is disabled")
        try:
            runner.require_writable()
        except RevisionStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        previous = runner.boot_id

        def replace_process() -> None:
            runner.release_for_exec()
            os.execv(sys.executable, [sys.executable, "-m", "nsad_control", *sys.argv[1:]])

        asyncio.get_running_loop().call_later(0.25, replace_process)
        return {"restarting": True, "previous_boot_id": previous}

    # ------------------------------------------------------------------ session
    @app.get("/api/session")
    async def session_status() -> dict:
        return runner.status()

    @app.get("/api/session/meta")
    async def session_meta() -> dict:
        if runner.session is None or runner.meta is None:
            raise HTTPException(status_code=409, detail="no active session")
        return runner.meta

    @app.post("/api/session/start")
    async def session_start(body: StartRequest) -> dict:
        if body.scenario not in SCENARIOS and body.scenario not in {e["id"] for e in catalogue_entries()}:
            raise HTTPException(status_code=404, detail=f"unknown scenario {body.scenario!r}")
        return await guard(runner.start_session)(body.scenario)

    @app.post("/api/session/play")
    async def session_play(body: PlayRequest) -> dict:
        return await guard(runner.play)(body.speed, body.session_id, body.rev)

    @app.post("/api/session/pause")
    async def session_pause(body: Targeted | None = None) -> dict:
        return await guard(runner.pause)(body.session_id if body else None, body.rev if body else None)

    @app.post("/api/session/speed")
    async def session_speed(body: SpeedRequest) -> dict:
        return await guard(runner.set_speed)(body.speed, body.session_id, body.rev)

    @app.post("/api/session/seek")
    async def session_seek(body: SeekRequest) -> dict:
        return await guard(runner.seek)(body.row, body.session_id, body.rev)

    @app.post("/api/session/comm-loss")
    async def session_comm_loss(body: CommLossRequest) -> dict:
        return await guard(runner.set_comm_loss)(body.active, body.session_id, body.rev)

    class HistoryResponse(StreamingResponse):
        """Reserve a shared reader slot for the lifetime of the ASGI send, including cancellation."""
        async def __call__(self, scope, receive, send):
            if runner.readers >= 4:
                raise HTTPException(status_code=429, detail="history reader limit")
            runner.readers += 1
            try:
                async def bounded_send(message):
                    await asyncio.wait_for(send(message), timeout=30)
                await super().__call__(scope, receive, bounded_send)
            finally:
                runner.readers -= 1

    def array_stream(meta, field, iterator):
        def parts():
            yield dumps(meta)[:-1] + ',"' + field + '":['
            for i, item in enumerate(iterator):
                yield ("," if i else "") + dumps(item)
            yield "]}"
        return HistoryResponse(parts(), media_type="application/json")

    def readable():
        session = runner.session
        if session is None:
            raise HTTPException(status_code=409, detail="no active session")
        try:
            runner.require_history()
        except RevisionStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return session

    def pin(log, *bounds):
        # Translate only pre-header refusal. Streaming integrity errors must abort the stream.
        try:
            return log.snapshot(*bounds)
        except RevisionStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/session/records")
    async def session_records(start: int = Query(0, ge=0), end: int | None = Query(None, ge=0)):
        async with runner.lock:
            session = readable()
            meta = {"session_id": session.session_id, "rev": session.rev, "head": session.next_row, "start": start}
            if isinstance(session.records, Log):
                return array_stream(meta, "records", pin(session.records, start, end))
            return {**meta, "records": session.records[start:end]}

    @app.get("/api/session/control-log")
    async def session_control_log():
        async with runner.lock:
            session = readable()
            meta = {"session_id": session.session_id}
            if isinstance(session.control_log, Log):
                return array_stream(meta, "entries", pin(session.control_log))
            return {**meta, "entries": list(session.control_log)}

    # -------------------------------------------------------------- checkpoints
    @app.get("/api/checkpoints")
    async def checkpoints() -> dict:
        return {"checkpoints": runner.checkpoints, "storage": "trusted local storage"}

    @app.post("/api/checkpoints")
    async def checkpoint_save(body: Targeted | None = None) -> dict:
        return await guard(runner.save_checkpoint)(body.session_id if body else None,
                                             body.rev if body else None)

    @app.post("/api/checkpoints/{checkpoint_id}/restore")
    async def checkpoint_restore(checkpoint_id: str) -> dict:
        return await guard(runner.restore)(checkpoint_id)

    # ------------------------------------------------------------------- export
    async def _snapshot():
        async with runner.lock:
            session = runner.session
            if session is None:
                raise HTTPException(status_code=409, detail="no active session")
            if session.history:
                readable()
                projection = session.history.index.projection
                return session.session_id, pin(session.records), pin(session.control_log), projection
            return session.session_id, list(session.records), list(session.control_log), None

    @app.get("/api/export/records.jsonl")
    async def export_records() -> StreamingResponse:
        """The observation log: one JSON line per source row, strict JSON."""
        session_id, records, _, _ = await _snapshot()
        lines = (dumps(record) + "\n" for record in records)
        headers = {"Content-Disposition": f'attachment; filename="{session_id}-records.jsonl"'}
        return HistoryResponse(lines, media_type="application/x-ndjson", headers=headers)

    @app.get("/api/export/events.jsonl")
    async def export_events() -> StreamingResponse:
        """Engine, preprocessor and control events with their three clocks."""
        session_id, records, control, projection = await _snapshot()

        def lines():
            for record in records:
                for event in record["events"]:
                    if projection is not None:
                        projection.check_pin()
                    yield dumps({
                        "returned_at": {"row": record["row"], "frame_id": record.get("frame_id"),
                                        "timestamp": record.get("timestamp"),
                                        "wall_utc": record["returned_wall_utc"]},
                        "epoch_id": record["epoch_id"], "data_origin": record["origin"], **event,
                    }) + "\n"
            for entry in control:
                yield dumps(entry) + "\n"

        headers = {"Content-Disposition": f'attachment; filename="{session_id}-events.jsonl"'}
        return HistoryResponse(lines(), media_type="application/x-ndjson", headers=headers)

    # ---------------------------------------------------------------- websocket
    @app.websocket("/ws")
    async def stream(websocket: WebSocket, session: str | None = None, rev: int = -1,
                     cursor: int = 0, control: int = 0) -> None:
        """Ordered delivery by cursor.  A reconnect resumes; it never re-triggers processing."""
        try:
            runner.require_history()
        except RevisionStateError:
            await websocket.close(code=1013)
            return
        if runner.readers >= 4:
            await websocket.close(code=1013)
            return
        runner.readers += 1
        try:
            await serve_stream(websocket, session, rev, cursor, control)
        finally:
            runner.readers -= 1

    async def serve_stream(websocket, session, rev, cursor, control):
        await websocket.accept()
        client_session, client_rev, client_cursor, client_control = session, rev, max(0, cursor), max(0, control)
        seen_version = -1
        last_status = 0.0
        loop = asyncio.get_running_loop()
        try:
            await websocket.send_text(dumps({"type": "hello", "server": runner.server_info()}))
            while True:
                messages: list[str] = []
                async with runner.lock:
                    current = runner.session
                    version = runner.version
                    runner.require_history()
                    if current is None:
                        if client_session is not None:
                            client_session = None
                            messages.append(dumps({"type": "session", "session": None}))
                    else:
                        if current.session_id != client_session:
                            client_session, client_rev = current.session_id, current.rev
                            client_cursor = client_control = 0
                            messages.append(dumps({"type": "session", "session": current.describe(),
                                                   "meta": runner.meta}))
                        elif current.rev != client_rev:
                            # A revision this session object never issued (e.g. the same
                            # checkpoint restored again) keeps neither rows nor control entries.
                            foreign = client_rev not in current.known_revs
                            keep = min(current.keep_since(client_rev), client_cursor)
                            control_keep = 0 if foreign else min(client_control, len(current.control_log))
                            client_rev, client_cursor, client_control = current.rev, keep, control_keep
                            messages.append(dumps({"type": "reset", "rev": current.rev, "keep_until": keep,
                                                   "control_keep_until": control_keep,
                                                   "session": current.describe(), "meta": runner.meta}))
                        batch = current.records[client_cursor:client_cursor + _WS_BATCH]
                        if batch:
                            messages.append(dumps({"type": "records", "rev": current.rev,
                                                   "start": client_cursor, "records": batch}))
                            client_cursor += len(batch)
                        entries = current.control_log[client_control:client_control + _WS_BATCH]
                        if entries:
                            messages.append(dumps({"type": "control", "entries": entries}))
                            client_control += len(entries)
                    backlog = current is not None and (client_cursor < len(current.records)
                                                       or client_control < len(current.control_log))
                    if version != seen_version or loop.time() - last_status > 1.0:
                        messages.append(dumps({"type": "status", **runner.status()}))
                        last_status = loop.time()
                    seen_version = version
                for message in messages:
                    runner.require_history()
                    await asyncio.wait_for(websocket.send_text(message), timeout=30)
                if not backlog:
                    await runner.wait_change(seen_version, 1.0)
        except RevisionStateError:
            await websocket.close(code=1011)
        except (WebSocketDisconnect, RuntimeError):
            return

    if FRONTEND_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def frontend(path: str) -> FileResponse:
            if path == "api" or path.startswith(("api/", "ws")):
                raise HTTPException(status_code=404, detail="not found")
            candidate = (FRONTEND_DIST / path).resolve()
            if path and FRONTEND_DIST in candidate.parents and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app
