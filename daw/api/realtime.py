"""Private full-duplex dashboard control. Remote agents use the opt-in Studio transport."""

import asyncio
import json
import secrets
from contextlib import suppress

from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from daw.realtime.device import outputs
from daw.realtime.protocol import Open, command
from daw.realtime.worker import Worker
from daw.studio.limits import ArrangementLimit
from daw.studio.models import ProjectError


async def message(ws):
    data = await ws.receive()
    if data["type"] == "websocket.disconnect":
        raise WebSocketDisconnect()
    value = data.get("text")
    if not value or len(value) > 2048:
        raise ProjectError("Invalid live control message.")
    return value


async def forward(ws, worker, setup, timeout):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    connected = False
    loading = set()
    while True:
        # Never unpickle plugin-process data. PCM frames are fixed size and
        # control updates use a separate JSON envelope on the same private pipe.
        async with asyncio.timeout_at(deadline):
            packet = await asyncio.to_thread(worker.pipe.recv_bytes, 4 * 1024**2)
        if packet.startswith(b"\0"):
            if setup.output != "browser" or len(packet) != 1 + 8 * setup.frames:
                raise ProjectError("Invalid audio block.")
            await ws.send_bytes(packet[1:])
        else:
            status = json.loads(packet)
            await ws.send_json(status)
            if status["type"] == "error":
                return
            # Initial load progress shares the full startup budget. A later
            # instrument change can also outlast the normal stream heartbeat.
            if status["type"] == "ready":
                connected = True
            if connected:
                if status["type"] == "instrument":
                    if status["state"] == "loading":
                        if not loading:
                            deadline = loop.time() + timeout
                        loading.add(status["track"])
                    else:
                        loading.discard(status["track"])
                if not loading:
                    deadline = loop.time() + 10


async def controls(ws, queue):
    while True:
        await queue.put(command.validate_json(await message(ws)))


async def push(queue, worker):
    while True:
        data = await queue.get()
        await asyncio.to_thread(worker.send, data)


async def monitor(state, setup, revision, queue):
    seen = setup.revision
    while True:
        await asyncio.sleep(0.15)
        if revision != state.config_revision or state.invalid:
            raise ProjectError("Host configuration changed. Reconnect real-time audio.")
        snapshot = await asyncio.to_thread(state.studio.live_update, setup.project, seen)
        if snapshot:
            seen, song = snapshot
            await queue.put((seen, song))


async def bridge(ws, state, setup):
    revision = state.config_revision
    settings = state.settings.model_copy(update={"disabled_instruments": {}})
    song = await asyncio.to_thread(state.studio.snapshot, True, setup.project, setup.revision)
    worker = await asyncio.to_thread(Worker, settings, setup, state.studio.folder, song)
    queue = asyncio.Queue(maxsize=256)
    tasks = [
        asyncio.create_task(job)
        for job in (
            forward(ws, worker, setup, settings.render_timeout_seconds),
            controls(ws, queue),
            push(queue, worker),
            monitor(state, setup, revision, queue),
        )
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(worker.close)


def register(app, state, authority, token, refresh):
    lock = asyncio.Lock()

    @app.get("/api/studio/outputs")
    def devices():
        return outputs()

    @app.websocket("/api/studio/realtime")
    async def connect(ws: WebSocket):
        # HTTP middleware does not run on WebSocket upgrades.
        if (
            not ws.client
            or ws.client.host != "127.0.0.1"
            or ws.headers.getlist("host") != [authority]
            or ws.headers.getlist("origin") != ["http://" + authority]
            or ws.scope["query_string"]
        ):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            async with asyncio.timeout(5):
                if not secrets.compare_digest((await message(ws)).encode(), token.encode()):
                    await ws.close(code=1008)
                    return
                setup = Open.model_validate_json(await message(ws))
            # Switching projects can connect before the old worker has exited.
            # Never take ownership away from an active dashboard.
            try:
                await asyncio.wait_for(lock.acquire(), timeout=2)
            except TimeoutError:
                raise ProjectError(
                    "Real-time audio is already open in another Studio tab."
                ) from None
            try:
                if not hasattr(state, "studio"):
                    raise ProjectError("The host is starting.")
                await refresh(state)
                await bridge(ws, state, setup)
            finally:
                lock.release()
        except WebSocketDisconnect:
            return
        except (
            HTTPException,
            ValidationError,
            ProjectError,
            TimeoutError,
            OSError,
            EOFError,
            ValueError,
        ) as exc:
            detail = (
                str(exc)
                if isinstance(exc, ProjectError)
                else "Real-time audio stopped. Check the audio device and plugins, then reconnect."
            )
            with suppress(WebSocketDisconnect, RuntimeError, OSError):
                error = {"type": "error", "detail": detail}
                if isinstance(exc, ProjectError):
                    error["status"] = exc.status
                if isinstance(exc, ArrangementLimit):
                    error["limits"] = exc.limits
                await ws.send_json(error)
        finally:
            with suppress(WebSocketDisconnect, RuntimeError, OSError):
                await ws.close()
