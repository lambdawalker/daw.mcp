"""Authenticated remote previews, isolated from local Studio playback and WAV export."""

import asyncio
from contextlib import suppress
from time import monotonic

import anyio
from fastapi import Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from daw.api import ai_session
from daw.api.body import json_object
from daw.client.audio import Analyzer
from daw.config.files import config_stamp
from daw.realtime.preview import PACKET, STRIDE, Preview, Timeline, select, serve_preview
from daw.realtime.worker import Worker
from daw.studio.limits import ArrangementLimit, check_live
from daw.studio.models import ProjectError

IDLE = 30


class Session:
    """Only one remote preview can load a graph. Release it even on client cancellation."""

    def __init__(self, connection, pid):
        self.state = connection.app.state
        self.pid = pid
        self.mode = connection.scope["path"].rsplit("/", 1)[-1]
        self.key = ai_session.credential(connection)
        self.worker = None
        self.active = False
        self.due = None

    def check(self):
        self.state.access.authorize(self.key)
        if self.state.invalid or self.state.config_revision != self.config:
            raise ProjectError("Host configuration changed. Reconnect.", 503)

    async def open(self, options, *, live=False):
        self.config = self.state.config_revision
        self.check()
        if options.loop and not live:
            raise ProjectError("Looping requires WebSocket /listen")
        if self.state.preview.locked():
            raise HTTPException(429, "Preview busy", headers={"Retry-After": "1"})
        await self.state.preview.acquire()
        self.active = True
        store = self.state.studio
        self.stamp = self.state.settings._source_stamp
        settings = self.state.settings.model_copy(update={"disabled_instruments": {}})
        self.timeout = settings.render_timeout_seconds
        self.live = live
        song = await asyncio.to_thread(store.snapshot, False, self.pid, options.revision)
        self.clock = Timeline(options, song, settings.sample_rate)
        self.check()
        chosen = select(song, options)
        # Validate the selected tracks here so the agent gets the actual counts
        # before the child process reduces plugin failures to a generic error.
        check_live(chosen, settings)
        self.state.monitor.preview(self.mode, options.revision)

        # Process creation may copy a large song on Windows. Finish acquiring ownership
        # even when a peer disconnects before the first packet.
        def start():
            self.worker = Worker(settings, self.pid, store.folder, chosen, target=serve_preview)

        await anyio.to_thread.run_sync(start)

    def render(self, info, update):
        pipe = self.worker.pipe
        self.worker.send((info["start_frame"], info["frames"], update))
        data = pipe.recv_bytes(PACKET * STRIDE + 1)
        # Never unpickle results from the plugin process.
        if data == b"invalid":
            raise ProjectError("Check the selected instruments, parameters and live limits")
        if not data.startswith(b"\0") or len(data) != 1 + info["frames"] * STRIDE:
            raise ProjectError("Preview failed. Check the instruments.", 503)
        return data[1:]

    def check_source(self):
        store = self.state.studio
        store.check_shared(self.pid)
        # The standalone renderer may have no dashboard watcher. Fail closed even
        # when a simultaneous WAV render is delaying a pending whitelist refresh.
        if (
            self.stamp is not None
            and config_stamp(store.folder.parent / "config.yaml") != self.stamp
        ):
            raise ProjectError("Host configuration changed. Reconnect.", 503)

    async def pull(self):
        self.check()
        clock = self.clock
        store = self.state.studio
        update = None
        if self.live:
            change = await asyncio.to_thread(
                store.live_update, self.pid, clock.revision, local=False
            )
            if change:
                rev, song = change
                update = select(song, clock.options)
                check_live(update, self.state.settings)
                clock.advance_version(rev, song, clock.position / clock.per_beat)
        info = clock.next_packet()
        if info is None:
            return None
        try:
            async with asyncio.timeout(self.timeout):
                data = await asyncio.to_thread(self.render, info, update)
        except TimeoutError:
            raise
        except (EOFError, OSError) as exc:
            raise ProjectError("Preview process stopped", 503) from exc
        if clock.options.speed == "realtime":
            if self.due is not None:
                await asyncio.sleep(max(0, self.due - monotonic()))
            self.due = monotonic() + info["frames"] / clock.rate
        # Revalidate *after* loading a VST, processing or waiting for the sample clock.
        await asyncio.to_thread(self.check_source)
        self.check()
        self.state.monitor.preview(self.mode, clock.revision, round(info["beat"], 2))
        return info, data

    async def close(self):
        if self.active:
            try:
                if self.worker:
                    with anyio.CancelScope(shield=True):
                        await anyio.to_thread.run_sync(self.worker.close)
            finally:
                self.active = False
                self.state.monitor.preview()
                self.state.preview.release()


async def lifetime(request: Request, pid: str):
    session = Session(request, pid)
    try:
        yield session
    finally:
        await session.close()


class AudioResponse(StreamingResponse):
    async def stream_response(self, send):
        async def bounded(message):
            async with asyncio.timeout(IDLE):
                await send(message)

        await super().stream_response(bounded)


def add_previews(router, body):
    base = "/projects/{pid}"
    preview = Depends(lifetime)

    @router.post(base + "/stream")
    async def stream(request: Request, session=preview):
        options = await body(request, Preview)
        await session.open(options)
        # Report routing, startup and plugin failures before committing HTTP 200.
        first = await session.pull()
        meta = session.clock.metadata()

        async def packets():
            yield first[1]
            # Once headers are sent, end a failed stream early. The client must
            # verify X-Audio-Frames rather than accepting a truncated result.
            with suppress(HTTPException, ProjectError, TimeoutError, OSError):
                while packet := await session.pull():
                    yield packet[1]
            # Release before the EOF reaches a client that may immediately compare
            # another take. The request dependency also covers disconnects.
            await session.close()

        return AudioResponse(
            packets(),
            media_type="application/octet-stream",
            headers={
                **ai_session.PRIVATE,
                "X-Accel-Buffering": "no",
                "X-Project-Revision": str(meta["revision"]),
                "X-Audio-Format": meta["format"],
                "X-Audio-Channels": "2",
                "X-Audio-Sample-Rate": str(meta["sample_rate"]),
                "X-Audio-Start-Frame": str(meta["start_frame"]),
                "X-Audio-Frames": str(meta["frames"]),
                "X-Audio-BPM": str(meta["bpm"]),
            },
        )

    @router.post(base + "/analyze")
    async def analyze(request: Request, session=preview):
        options = await body(request, Preview)
        if options.speed != "maximum":
            raise ProjectError("Use maximum speed for analysis")
        await session.open(options)
        analysis = Analyzer()
        while packet := await session.pull():
            await asyncio.to_thread(analysis.add_pcm, packet[1], session.clock.rate)
        await session.close()
        return {**session.clock.metadata(), **await asyncio.to_thread(analysis.result)}


async def read_object(ws):
    async with asyncio.timeout(IDLE):
        msg = await ws.receive()
    if msg["type"] == "websocket.disconnect":
        raise WebSocketDisconnect()
    data = msg.get("text")
    if not data or len(data) > 8192:
        raise ProjectError("Send a small JSON object")
    return json_object(data)


async def listen(ws: WebSocket, pid: str, refresh):
    # WebSocket upgrades bypass FastAPI's HTTP authentication dependencies.
    if ws.scope["query_string"] or "origin" in ws.headers:
        await ws.close(code=1008)
        return
    try:
        session = Session(ws, pid)
        session.state.access.authorize(session.key)
    except HTTPException:
        await ws.close(code=1008)
        return
    await ws.accept()
    started = monotonic()
    try:
        try:
            data = await read_object(ws)
            options = Preview.model_validate({"speed": "realtime", **data})
            await refresh(session.state)
            await session.open(options, live=True)
            await ws.send_json({"type": "ready", **session.clock.metadata()})
            while True:
                command = await read_object(ws)
                if command == {"action": "stop"}:
                    break
                if command != {"action": "next"}:
                    raise ProjectError("Expected next or stop")
                packet = await session.pull()
                if packet is None:
                    break
                async with asyncio.timeout(IDLE):
                    await ws.send_json(packet[0])
                    await ws.send_bytes(packet[1])
            await session.close()
            await ws.send_json({"type": "end"})
            await ws.close()
        except (
            HTTPException,
            ProjectError,
            ValueError,
            ValidationError,
            RecursionError,
            TimeoutError,
            OSError,
        ) as exc:
            await session.close()
            if isinstance(exc, HTTPException):
                status, detail = exc.status_code, exc.detail
            elif isinstance(exc, ProjectError):
                status, detail = exc.status, str(exc)
            elif isinstance(exc, TimeoutError):
                status, detail = 504, "Preview timed out"
            else:
                status, detail = 422, "Invalid preview or unavailable host"
            error = {"type": "error", "status": status, "detail": detail}
            if isinstance(exc, ArrangementLimit):
                error["limits"] = exc.limits
                session.state.monitor.record("/studio/listen", status, started, exc.limits)
            await ws.send_json(error)
            await ws.close(code=1008)
    except (WebSocketDisconnect, OSError):
        pass
    finally:
        await session.close()
