"""One editing surface for the private dashboard and authenticated AI clients."""

import asyncio
import json
import sqlite3
import struct
import wave
from functools import partial
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.routing import APIRoute
from pydantic import ValidationError

from daw.api.body import bounded_body, json_object
from daw.api.preview import add_previews
from daw.realtime.preview import Preview
from daw.render.midi import InvalidRender
from daw.render.worker import WorkerUnavailable
from daw.studio.editing import apply
from daw.studio.guide import GUIDE
from daw.studio.limits import ArrangementLimit
from daw.studio.media import import_audio, inspect_wav
from daw.studio.models import (
    MAX_DOCUMENT,
    MAX_UPLOAD,
    Bounce,
    Edits,
    Import,
    NewProject,
    ProjectError,
    Share,
    Song,
    Version,
)
from daw.studio.sequence import export_midi, import_midi
from daw.studio.template import groove
from daw.studio.transport import Command, Monitor


class StudioRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def checked(request: Request):
            try:
                response = await handle(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            except ArrangementLimit as exc:
                request.state.arrangement_limits = exc.limits
                return JSONResponse(
                    {"detail": str(exc), "limits": exc.limits},
                    status_code=exc.status,
                    headers={"Cache-Control": "no-store"},
                )
            except ProjectError as exc:
                raise HTTPException(exc.status, str(exc)) from None
            except ValidationError as exc:
                error = exc.errors(include_input=False, include_url=False)[0]
                field = ".".join(str(v) for v in error["loc"])[:128] or "Project"
                raise HTTPException(422, f"{field} — {error['msg']}") from None
            except InvalidRender as exc:
                raise HTTPException(422, str(exc)) from None
            except (
                ValueError,
                TypeError,
                OverflowError,
                RecursionError,
                EOFError,
                wave.Error,
                struct.error,
            ):
                raise HTTPException(422, "Invalid project, MIDI or PCM WAV data") from None
            except TimeoutError:
                raise HTTPException(504, "Studio operation timed out") from None
            except (OSError, sqlite3.Error, WorkerUnavailable):
                raise HTTPException(503, "Check host storage and instrument status") from None

        return checked


async def body(request, model):
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise ProjectError("Send application/json", 415)
    async with asyncio.timeout(30):
        raw = await bounded_body(request, MAX_DOCUMENT)
    return await asyncio.to_thread(lambda: model.model_validate(json_object(raw.decode())))


async def document_response(operation, *args, status_code=200, **kwargs):
    # Serializing a large arrangement should not stall the transport or the dashboard.
    return await asyncio.to_thread(
        lambda: JSONResponse(operation(*args, **kwargs), status_code=status_code)
    )


def info(document):
    for track in document["song"]["tracks"]:
        for clip in track["clips"]:
            clip["note_count"] = len(clip.pop("notes"))
            clip["event_count"] = len(clip.pop("events"))
    for asset in document["assets"]:
        del asset["peaks"]
    return document


def check_routes(song, settings, previous=None):
    existing = {t.alias for t in previous.tracks} if previous else set()
    if any(
        t.alias and t.alias not in settings.instruments and t.alias not in existing
        for t in song.tracks
    ):
        raise ProjectError("Select an enabled VST alias or use a built-in instrument")
    return song


def studio_router(host=None, refresh=None):
    local = host is not None

    async def identify(request: Request):
        state = host if local else request.app.state
        if not hasattr(state, "studio") or not hasattr(state, "worker"):
            raise HTTPException(503, "Studio is starting")
        request.state.renderer = state
        request.state.store = state.studio

    router = APIRouter(prefix="/studio", route_class=StudioRoute, dependencies=[Depends(identify)])

    @router.get("")
    async def guide():
        return PlainTextResponse(GUIDE)

    @router.get("/schema")
    def schema():
        return {
            m.__name__: m.model_json_schema()
            for m in (Song, NewProject, Edits, Bounce, Import, Command, Preview)
        }

    @router.get("/instruments")
    def instruments(request: Request):
        state = request.state.renderer
        return JSONResponse(
            {
                "instruments": state.worker.catalog,
                "max_duration_seconds": state.settings.max_duration_seconds,
                "sample_rate": state.settings.sample_rate,
                "tail_seconds": state.settings.default_tail_seconds,
            }
        )

    @router.get("/projects")
    def projects(request: Request):
        result = {"projects": request.state.store.listing(local)}
        if local:
            # The UI only needs full parameter lists after a change or a plugin load.
            state = request.state.renderer
            result["config_revision"] = state.config_revision
            result["instruments"] = {k: v["status"] for k, v in state.worker.catalog.items()}
        return result

    @router.post("/projects", status_code=201)
    async def create(request: Request):
        data = await body(request, NewProject)
        if data.template and data.song:
            raise ProjectError("Choose song or template")
        song = groove() if data.template else (data.song or Song())
        check_routes(song, request.state.renderer.settings)
        return await document_response(request.state.store.create, local, song, status_code=201)

    base = "/projects/{pid}"

    @router.get(base)
    def read(pid: str, request: Request):
        return JSONResponse(request.state.store.get(local, pid))

    @router.get(base + "/summary")
    def summary(pid: str, request: Request):
        return JSONResponse(info(request.state.store.get(local, pid)))

    @router.get(base + "/tracks/{tid}")
    def track(pid: str, tid: str, request: Request):
        doc = request.state.store.get(local, pid)
        for item in doc["song"]["tracks"]:
            if item["id"] == tid:
                return JSONResponse({"revision": doc["revision"], "track": item})
        raise ProjectError("Track not found", 404)

    @router.post(base + "/edit")
    async def edit(pid: str, request: Request):
        data = await body(request, Edits)
        # The local editor can assign a newly saved sound before the next config poll.
        if local and refresh and any("instrument" in op.values for op in data.operations):
            await refresh(host)

        def transform(song):
            return check_routes(apply(song, data), request.state.renderer.settings, song)

        count = len(data.operations)
        action = (
            data.operations[0].op.replace("_", " ").capitalize() if count == 1 else f"{count} edits"
        )
        return await document_response(
            request.state.store.change, local, pid, data.revision, action, transform
        )

    @router.post(base + "/undo")
    @router.post(base + "/redo")
    async def history(pid: str, request: Request):
        data = await body(request, Version)
        undo = request.url.path.endswith("/undo")
        return await document_response(
            request.state.store.change,
            local,
            pid,
            data.revision,
            "Undo" if undo else "Redo",
            step=-1 if undo else 1,
        )

    @router.get(base + "/transport")
    def position(pid: str, request: Request):
        return request.state.store.control(pid)

    @router.post(base + "/transport")
    async def command(pid: str, request: Request):
        cmd = await body(request, Command)
        if cmd.action == "seek" and cmd.beat is None:
            raise ProjectError("Provide a beat to seek")
        return await asyncio.to_thread(request.state.store.control, pid, cmd)

    if local:

        @router.post(base + "/listen")
        async def listen(pid: str, request: Request):
            status = await body(request, Monitor)
            return await asyncio.to_thread(request.state.store.control, pid, monitor=status)

        @router.post(base + "/share")
        async def share(pid: str, request: Request):
            data = await body(request, Share)
            return await document_response(
                request.state.store.change,
                True,
                pid,
                data.revision,
                "Shared with AI" if data.shared else "Made private",
                shared=data.shared,
            )

        @router.post(base + "/delete")
        async def delete(pid: str, request: Request):
            data = await body(request, Version)
            return await asyncio.to_thread(request.state.store.delete, True, pid, data.revision)

    @router.get(base + "/midi")
    def midi(pid: str, request: Request):
        song = request.state.store.snapshot(local, pid)
        return Response(
            export_midi(song),
            media_type="audio/midi",
            headers={"Content-Disposition": "attachment; filename=arrangement.mid"},
        )

    @router.post(base + "/audio")
    @router.post(base + "/midi")
    async def upload(pid: str, request: Request):
        wav = request.url.path.endswith("/audio")
        state = request.state.renderer
        store = request.state.store
        meta = Import(
            revision=int(request.headers.get("x-revision", "0")),
            start=float(request.headers.get("x-start-beat", "0")),
            name=unquote(request.headers.get("x-clip-name", "Audio")),
            track=request.headers.get("x-track-id"),
        )
        if not wav and meta.track:
            raise ProjectError("MIDI import creates new tracks")
        mime = request.headers.get("content-type", "").split(";")[0]
        if mime != ("audio/wav" if wav else "audio/midi"):
            raise ProjectError("Send raw audio/wav or audio/midi", 415)
        if state.media_upload.locked():
            raise HTTPException(429, "Media import busy", headers={"Retry-After": "1"})
        async with state.media_upload:
            await asyncio.to_thread(store.snapshot, local, pid, meta.revision)
            async with asyncio.timeout(120):
                data = await bounded_body(
                    request, MAX_UPLOAD if wav else state.settings.max_midi_bytes
                )

            def ingest():
                if wav:
                    details = inspect_wav(data)
                    return store.change(
                        local,
                        pid,
                        meta.revision,
                        "Import audio",
                        lambda song: import_audio(song, details, meta.start, meta.name, meta.track),
                        asset=(details, data),
                    )
                return store.change(
                    local,
                    pid,
                    meta.revision,
                    "Import MIDI",
                    lambda song: import_midi(song, data, meta.start, state.settings),
                )

            return await document_response(ingest)

    async def admission(request: Request):
        state = request.state.renderer
        if local:
            await refresh(state)
        if state.lock.locked():
            raise HTTPException(429, "Renderer busy", headers={"Retry-After": "1"})
        async with state.lock:
            yield

    async def render(pid: str, request: Request):
        data = await body(request, Bounce)
        state = request.state.renderer
        store = request.state.store
        song = await asyncio.to_thread(store.snapshot, local, pid, data.revision)
        if local and request.url.path.endswith("/monitor"):
            if not data.track:
                raise ProjectError("Choose a monitor track")
            # Each browser fader receives an isolated, post-FX channel. Leave
            # headroom for PCM transport and restore it in the live mixer.
            song.master_db = -18
            for channel in song.tracks:
                channel.gain_db = channel.pan = 0
        state.monitor.render_started(
            [t.alias or t.instrument for t in song.tracks if not data.track or t.id == data.track]
        )
        try:
            wav, metrics = await asyncio.to_thread(
                state.worker.render_project, song, data, partial(store.audio, local, pid)
            )
        finally:
            state.monitor.render_finished()
        return Response(
            wav,
            media_type="audio/wav",
            headers={
                "X-Audio-Metrics": json.dumps(metrics, separators=(",", ":"), allow_nan=False),
                "X-Project-Revision": str(data.revision),
            },
        )

    router.post(base + "/render", dependencies=[Depends(admission)])(render)
    if local:
        router.post(base + "/monitor", dependencies=[Depends(admission)])(render)
    else:
        add_previews(router, body)
    return router
