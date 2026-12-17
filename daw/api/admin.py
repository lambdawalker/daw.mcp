"""Interactive, loopback-only host administration. Never mounted on the render API."""

import asyncio
import secrets
from contextlib import asynccontextmanager
from typing import Annotated

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError

from daw import ROOT
from daw.api import realtime
from daw.api.server import audition_wav, load_instruments, refresh
from daw.api.studio import studio_router
from daw.config.models import HostSettings
from daw.config.parallel import MAX_MANUAL_CHECKS
from daw.config.store import SettingsConflict, SettingsStore
from daw.plugins.presets import (
    DeleteSound,
    DraftID,
    DraftRef,
    OpenSound,
    OpenTrack,
    Presets,
    SaveSound,
)
from daw.plugins.whitelist import Whitelist
from daw.render.requests import Audition, LoadSelection
from daw.schema import MAX_INSTRUMENTS, Alias, StrictModel
from daw.studio.models import ProjectError

HOST = "127.0.0.1"
UI = ROOT / "admin_ui"


class Scan(StrictModel):
    full: bool = False


class PluginID(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{24}$")


class OpenEditor(PluginID):
    member: int | None = Field(default=None, ge=0)


class PlaySound(Audition):
    draft: DraftID | None = None


class Selection(PluginID):
    alias: Alias


class Change(Selection):
    allow: bool


ParallelChecks = Annotated[int, Field(ge=1, le=MAX_MANUAL_CHECKS)]


class CheckLimit(StrictModel):
    parallel_checks: ParallelChecks | None


class LoadLimit(StrictModel):
    parallel_loads: ParallelChecks | None


class SettingsEdit(StrictModel):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    settings: HostSettings


class BulkEnable(StrictModel):
    items: list[Selection] = Field(min_length=1, max_length=MAX_INSTRUMENTS)
    parallel_checks: ParallelChecks | None = None
    background: bool = False


async def payload(request: Request, model: type[StrictModel], limit: int = 4096):
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "Send JSON")
    data = bytearray()
    async for piece in request.stream():
        if len(data) + len(piece) > limit:
            raise HTTPException(413, "Request too large")
        data.extend(piece)
    try:
        return model.model_validate_json(data)
    except ValidationError as exc:
        if model in (OpenSound, SaveSound, DeleteSound, DraftRef, PlaySound, OpenTrack):
            raise HTTPException(
                422, "Check the alias and MIDI values. Each note needs a unique number and a name."
            ) from None
        if model is SettingsEdit:
            error = exc.errors()[0]
            field = ".".join(map(str, error["loc"])) or "Settings"
            raise HTTPException(422, f"{field} — {error['msg']}") from None
        if any(
            error["loc"] in (("parallel_checks",), ("parallel_loads",)) for error in exc.errors()
        ):
            raise HTTPException(
                422, f"Choose Auto or a whole number from 1 to {MAX_MANUAL_CHECKS}."
            ) from None
        raise HTTPException(422, "Invalid scan, selection or instrument alias.") from None


def create_admin(
    token: str, port: int, library: Whitelist, state=None, *, settings: SettingsStore | None = None
) -> FastAPI:
    settings = settings or SettingsStore()
    presets = Presets(library, settings.read)

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            await asyncio.to_thread(presets.close)

    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False, lifespan=lifespan
    )
    authority = f"{HOST}:{port}"
    auth = f"Bearer {token}".encode()

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        headers = request.headers
        if (
            not request.client
            or request.client.host != HOST
            or headers.getlist("host") != [authority]
            or headers.getlist("origin") not in ([], [f"http://{authority}"])
            or headers.get("sec-fetch-site", "none") not in ("none", "same-origin")
            or request.scope["query_string"]
        ):
            return JSONResponse({"detail": "Local host only"}, status_code=403)
        if request.scope["path"].startswith("/api/"):
            values = headers.getlist("authorization")
            if len(values) != 1 or not secrets.compare_digest(values[0].encode("latin1"), auth):
                return JSONResponse(
                    {"detail": "Open the private dashboard link from the host console."},
                    status_code=401,
                )
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": f"default-src 'self'; connect-src 'self' ws://{authority}; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            }
        )
        return response

    async def run(operation, *args):
        try:
            return await asyncio.to_thread(operation, *args)
        except OSError:
            raise HTTPException(500, "Cannot access local files. Check host permissions.") from None

    async def host_settings(operation, *args):
        try:
            return await run(operation, *args)
        except SettingsConflict:
            raise HTTPException(
                409, "Settings changed elsewhere. Reload and review your changes."
            ) from None
        except (ValueError, yaml.YAMLError):
            raise HTTPException(
                409, "Check config.yaml. Cannot safely read or update settings."
            ) from None

    @app.get("/api/settings")
    async def read_settings():
        return await host_settings(settings.snapshot)

    @app.post("/api/settings")
    async def save_settings(request: Request):
        edit = await payload(request, SettingsEdit)
        return await host_settings(settings.update, edit.settings, edit.revision)

    @app.get("/api/server")
    async def status():
        if state is None:
            return {"phase": "standalone"}
        return state.dashboard.snapshot()

    @app.post("/api/server/invite")
    async def invite():
        if state is None or not state.dashboard.listening:
            raise HTTPException(409, "Wait for the render server to start.")
        if state.dashboard.invite_error:
            raise HTTPException(409, state.dashboard.invite_error)
        return {"url": state.dashboard.address + state.access.invite()}

    @app.post("/api/server/parallel")
    async def load_limit(request: Request):
        limit = await payload(request, LoadLimit)
        return await host_settings(
            settings.update, HostSettings(parallel_loads=limit.parallel_loads)
        )

    @app.post("/api/server/load")
    async def load(request: Request):
        if state is None or not state.dashboard.listening:
            raise HTTPException(409, "Wait for the render server to start.")
        selection = await payload(request, LoadSelection)
        await load_instruments(state, selection.aliases)
        return state.dashboard.snapshot()

    @app.post("/api/scan")
    async def scan(request: Request):
        options = await payload(request, Scan)
        return await run(library.scan, options.full)

    @app.post("/api/editor")
    async def editor(request: Request):
        target = await payload(request, OpenEditor)
        return await run(library.open_editor, target.id, target.member)

    @app.get("/api/presets")
    async def sounds():
        return await host_settings(presets.list)

    @app.post("/api/presets/open")
    async def open_sound(request: Request):
        return await host_settings(presets.open, await payload(request, OpenSound))

    @app.get("/api/presets/draft")
    async def draft_progress():
        return await run(presets.progress)

    @app.post("/api/presets/track")
    async def edit_track(request: Request):
        target = await payload(request, OpenTrack)
        if state is None or not hasattr(state, "studio"):
            raise HTTPException(409, "Open a Studio project first.")
        try:
            song = await run(state.studio.snapshot, True, target.project, target.revision)
        except ProjectError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        track = next((t for t in song.tracks if t.id == target.track), None)
        if track is None:
            raise HTTPException(404, "Track not found.")
        return await host_settings(presets.open, target, track)

    @app.post("/api/presets/reopen")
    async def reopen_sound(request: Request):
        return await host_settings(presets.reopen, await payload(request, DraftRef))

    @app.post("/api/presets/save")
    async def save_sound(request: Request):
        await host_settings(presets.save, await payload(request, SaveSound, 65536))
        return await host_settings(presets.list)

    @app.post("/api/presets/delete")
    async def delete_sound(request: Request):
        await host_settings(presets.delete, await payload(request, DeleteSound))
        return await host_settings(presets.list)

    @app.post("/api/presets/discard")
    async def discard(request: Request):
        await run(presets.discard, await payload(request, DraftRef))
        return await host_settings(presets.list)

    @app.post("/api/presets/audition")
    async def play_sound(request: Request):
        note = await payload(request, PlaySound)
        if note.draft:
            return await audition_wav(presets.audition, note, note.draft)
        if state is None or not hasattr(state, "worker"):
            raise HTTPException(409, "Start the DAW server to audition saved instruments.")
        await refresh(state)
        if state.lock.locked():
            raise HTTPException(429, "Renderer busy. Try again in a moment.")
        async with state.lock:
            return await audition_wav(note.render, state.worker)

    @app.post("/api/whitelist")
    async def change(request: Request):
        edit = await payload(request, Change)
        return await run(library.change, edit.id, edit.allow, edit.alias)

    @app.post("/api/whitelist/enable")
    async def enable(request: Request):
        batch = await payload(request, BulkEnable, limit=8192)
        items = [(item.id, item.alias) for item in batch.items]
        return await run(library.enable_many, items, batch.parallel_checks, batch.background)

    @app.post("/api/whitelist/parallel")
    async def parallel(request: Request):
        limit = await payload(request, CheckLimit)
        return await run(library.set_parallel_checks, limit.parallel_checks)

    @app.get("/api/whitelist/progress")
    async def progress(request: Request):
        return await run(library.progress, request.headers.get("x-catalog-revision"))

    @app.get("/")
    def index():
        return FileResponse(UI / "index.html")

    @app.get("/admin.css")
    def css():
        return FileResponse(UI / "admin.css", media_type="text/css")

    @app.get("/admin.js")
    def js():
        return FileResponse(UI / "admin.js", media_type="text/javascript")

    @app.get("/server.js")
    def server_script():
        return FileResponse(UI / "server.js", media_type="text/javascript")

    @app.get("/settings.js")
    def settings_script():
        return FileResponse(UI / "settings.js", media_type="text/javascript")

    @app.get("/presets.js")
    def presets_script():
        return FileResponse(UI / "presets.js", media_type="text/javascript")

    @app.get("/plugin_filters.js")
    def filters():
        return FileResponse(UI / "plugin_filters.js", media_type="text/javascript")

    @app.get("/plugin_catalog.js")
    def catalog():
        return FileResponse(UI / "plugin_catalog.js", media_type="text/javascript")

    @app.get("/plugin_catalog.json")
    def descriptions():
        return FileResponse(UI / "plugin_catalog.json", media_type="application/json")

    if state is not None:
        realtime.register(app, state, authority, token, refresh)
        app.include_router(studio_router(state, refresh), prefix="/api")
    app.mount("/studio-ui", StaticFiles(directory=UI / "studio"), name="studio-ui")
    return app
