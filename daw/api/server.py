"""Authenticated HTTP boundary. Start with one Uvicorn worker on a private interface."""

import asyncio
import base64
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal
from uuid import uuid4

import yaml
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import ValidationError
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from daw.api import ai_session, preview
from daw.api.body import bounded_body, json_object
from daw.api.studio import studio_router
from daw.config.files import CONFIG_FILE, config_stamp, read_config
from daw.config.models import Settings
from daw.host.status import ActivityLog, HostStatus
from daw.plugins.catalog import LibrarySnapshot, PluginCatalog
from daw.render.midi import InvalidRender
from daw.render.pool import RenderPool
from daw.render.requests import Audition, LoadSelection, RenderOptions
from daw.render.worker import WorkerUnavailable
from daw.studio.store import Studio

AIRLOCK = Path(r"C:\MIDIAirlock\renders")
MAX_CONFIG = 64 * 1024
CHUNK_SIZE = 64 * 1024
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    token = os.environ.get("DAW_API_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise RuntimeError("Set DAW_API_TOKEN to a random URL-safe token of at least 32 characters")
    state = app.state
    state.access = ai_session.AgentAccess(token)
    state.catalog = PluginCatalog()
    state.studio = Studio(CONFIG_FILE.parent / ".studio")
    state.media_upload = asyncio.Lock()
    state.preview = asyncio.Lock()
    state.config_revision = 1
    state.monitor = getattr(state, "dashboard", None) or HostStatus()
    state.lock = asyncio.Lock()
    state.invalid = False
    try:
        state.settings = read_config()
        state.watch = state.settings._source_stamp is not None
    except (OSError, ValueError, yaml.YAMLError) as exc:
        if not hasattr(state, "dashboard"):
            raise
        state.settings = Settings(instruments={})
        state.watch = True
        state.invalid = not isinstance(exc, FileNotFoundError)
    state.monitor.begin(state.settings)
    state.worker = RenderPool(state.settings, state.monitor.update)
    state.monitor.finish(
        "Check config.yaml and instruments.yaml to enable rendering." if state.invalid else ""
    )
    watcher = asyncio.create_task(watch_config(state)) if hasattr(state, "dashboard") else None
    try:
        yield
    finally:
        if watcher:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
        await asyncio.to_thread(state.worker.close)


async def refresh(state):
    """Publish both files as one runtime snapshot between render operations."""
    try:
        if not state.watch:
            return
        stamp = config_stamp(CONFIG_FILE)
        if stamp == state.settings._source_stamp and not state.invalid:
            return
        if state.lock.locked():
            raise HTTPException(429, "Configuration change pending", headers={"Retry-After": "1"})
        async with state.lock:
            settings = await asyncio.to_thread(read_config)
            state.monitor.begin(
                settings, keep_instruments=settings.same_instruments_as(state.settings)
            )
            await asyncio.to_thread(state.worker.configure, settings)
            state.settings = settings
            state.config_revision += 1
            state.invalid = False
            state.monitor.finish()
    except (ValueError, OSError, EOFError, yaml.YAMLError, WorkerUnavailable):
        state.invalid = True
        state.monitor.finish("Check config.yaml and instruments.yaml to resume rendering.")
        raise HTTPException(503, "Host configuration unavailable") from None


async def watch_config(state):
    while True:
        await asyncio.sleep(1)
        with suppress(HTTPException):
            await refresh(state)


async def authorize(request: Request):
    state = request.app.state
    state.access.authorize(ai_session.credential(request))
    # A revoked alias must not be accessible while the worker is being updated.
    await refresh(state)


async def admit(request: Request):
    # FastAPI keeps a request-scoped dependency until the WAV has been sent.
    # This bounds upload, render and slow-client response memory together.
    lock = request.app.state.lock
    if lock.locked():
        raise HTTPException(429, "Renderer busy", headers={"Retry-After": "1"})
    async with lock:
        yield


app = FastAPI(
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)
app.add_middleware(ActivityLog)
app.include_router(ai_session.router)
render_api = APIRouter(dependencies=[Depends(authorize)])


def launcher_app() -> FastAPI:
    """Provision a per-run token only for the run-server launchers."""
    if not os.environ.get("DAW_API_TOKEN"):
        token = secrets.token_urlsafe(32)
        os.environ["DAW_API_TOKEN"] = token
        print(f"DAW_API_TOKEN={token}", flush=True)
    return app


@render_api.get("/health")
async def health(request: Request):
    worker = request.app.state.worker
    catalog = worker.catalog
    loaded = [key for key, info in catalog.items() if info["loaded"]] if worker.alive else []
    available = (
        [key for key, info in catalog.items() if info.get("status") != "failed"]
        if worker.alive
        else []
    )
    status = "ok" if len(available) == len(catalog) else "degraded"
    return {
        "status": status if available else "unavailable",
        "sample_rate": request.app.state.settings.sample_rate,
        "loaded_instruments": loaded,
        "available_instruments": available,
    }


@render_api.get("/limits")
async def limits(request: Request):
    """Only expose values needed to prepare render requests."""
    settings = request.app.state.settings
    return JSONResponse(
        {
            "max_duration_seconds": settings.max_duration_seconds,
            "max_tail_seconds": settings.max_tail_seconds,
            "default_tail_seconds": settings.default_tail_seconds,
            "render_timeout_seconds": settings.render_timeout_seconds,
            "max_midi_bytes": settings.max_midi_bytes,
            "max_events": settings.max_events,
            "max_parts": settings.max_parts,
            "sample_rate": settings.sample_rate,
            "bit_depth": settings.bit_depth,
            "json_saves_enabled": bool(settings.max_saved_files and settings.max_saved_bytes),
        },
        headers=ai_session.PRIVATE,
    )


@render_api.get("/catalog")
def catalog(
    request: Request,
    q: str = Query(default="", max_length=120),
    kind: Literal["instrument", "effect", "host", "utility", "unknown"] | None = None,
    status: Literal["disabled", "enabled", "checking", "failed", "missing"] | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
):
    """Read metadata off the event loop, without acquiring the render lock."""
    state = request.app.state
    library = getattr(state, "library", None)
    snapshot = library.catalog_snapshot() if library is not None else LibrarySnapshot()
    failures = {k for k, entry in state.worker.catalog.items() if entry.get("status") == "failed"}
    result = state.catalog.page(
        snapshot,
        state.settings,
        failures,
        q=q,
        kind=kind,
        status=status,
        offset=offset,
        limit=limit,
    )
    return JSONResponse(result, headers=ai_session.PRIVATE)


@render_api.get("/instruments")
async def instruments(request: Request):
    worker = request.app.state.worker
    if not worker.alive:
        return {alias: {"loaded": False, "parameters": {}} for alias in worker.catalog}
    return worker.catalog


async def audition_wav(render, *args):
    try:
        wav, metrics = await asyncio.to_thread(render, *args)
    except InvalidRender as exc:
        raise HTTPException(422, str(exc)) from None
    except TimeoutError:
        raise HTTPException(504, "Audition timed out") from None
    except WorkerUnavailable:
        raise HTTPException(503, "Instrument unavailable. Check the patch and license.") from None
    return Response(
        wav,
        media_type="audio/wav",
        headers={
            "Cache-Control": "no-store",
            "X-Audio-Metrics": json.dumps(metrics, allow_nan=False),
        },
    )


@render_api.post("/instruments/audition", dependencies=[Depends(admit)])
async def audition(request: Request):
    if (
        request.query_params
        or request.headers.get("content-type", "").split(";")[0] != "application/json"
    ):
        raise HTTPException(400, "Send the audition as JSON")
    try:
        note = Audition.model_validate(json_object((await bounded_body(request, 2048)).decode()))
    except (ValueError, RecursionError):
        raise HTTPException(422, "Choose an enabled alias and a valid MIDI note") from None
    return await audition_wav(note.render, request.app.state.worker)


async def load_instruments(state, aliases):
    # Called by both the private dashboard and the authenticated renderer.
    await refresh(state)
    if state.lock.locked():
        raise HTTPException(429, "Renderer busy", headers={"Retry-After": "1"})
    async with state.lock:
        try:
            return await asyncio.to_thread(state.worker.load, aliases)
        except InvalidRender as exc:
            raise HTTPException(422, str(exc)) from None
        except TimeoutError:
            raise HTTPException(504, "Instrument loading timed out") from None
        except WorkerUnavailable:
            raise HTTPException(503, "Instrument unavailable. Check the dashboard.") from None


@render_api.post("/instruments/load")
async def load(request: Request):
    if (
        request.query_params
        or request.headers.get("content-type", "").split(";")[0] != "application/json"
    ):
        raise HTTPException(400, "Send a JSON body containing aliases")
    try:
        selection = LoadSelection.model_validate(
            json_object((await bounded_body(request, 8192)).decode())
        )
    except (ValueError, RecursionError):
        raise HTTPException(422, "Specify a list of instrument aliases") from None
    return await load_instruments(request.app.state, selection.aliases)


async def multipart(body: bytearray, boundary: bytes, limit: int) -> tuple[bytes, dict]:
    if not re.fullmatch(rb"[a-zA-Z0-9'()+_,./:=?-]{1,70}", boundary):
        raise HTTPException(400, "Invalid multipart boundary")

    async def chunks():
        yield bytes(body)

    headers = Headers({"content-type": "multipart/form-data; boundary=" + boundary.decode("ascii")})
    parser = MultiPartParser(headers, chunks(), max_files=1, max_fields=1, max_part_size=MAX_CONFIG)
    parser.spool_max_size = len(body) + 1  # Even rejected uploads stay in memory.
    form = await parser.parse()
    try:
        if set(form) != {"midi", "config"} or len(form.multi_items()) != 2:
            raise HTTPException(400, "Expected one midi file and one config field")
        upload, config = form["midi"], form["config"]
        if not isinstance(upload, UploadFile) or not isinstance(config, str):
            raise HTTPException(400, "Invalid multipart fields")
        return await upload.read(limit + 1), json_object(config)
    finally:
        await form.close()


async def parse_request(request: Request, settings: Settings) -> tuple[bytes, RenderOptions]:
    limit = settings.max_midi_bytes
    try:
        media, params = parse_options_header(request.headers.get("content-type", ""))
        if media == b"application/json":
            encoded_limit = 4 * ((limit + 2) // 3)
            body = await bounded_body(request, encoded_limit + MAX_CONFIG)
            config = json_object(body.decode("utf-8"))
            encoded = config.pop("midi_base64", None)
            if not isinstance(encoded, str):
                raise HTTPException(400, "Expected a base64 string in midi_base64")
            if len(encoded) > encoded_limit or len(body) - len(encoded) > MAX_CONFIG:
                raise HTTPException(413, "Request too large")
            data = base64.b64decode(encoded, validate=True)
        elif media == b"multipart/form-data":
            body = await bounded_body(request, limit + MAX_CONFIG + 8192)
            data, config = await multipart(body, params.get(b"boundary", b""), limit)
        else:
            raise HTTPException(415, "Use multipart/form-data or application/json")
        if len(data) > limit:
            raise HTTPException(413, "MIDI upload too large")
        return data, RenderOptions.model_validate(config)
    except ValidationError:
        raise HTTPException(422, "Invalid routing, mix or parameter options") from None
    except (ValueError, RecursionError, MultiPartException, MultipartParseError):
        raise HTTPException(400, "Malformed request") from None


def save_wav(wav: bytes, settings: Settings) -> str:
    if not AIRLOCK.is_absolute() or AIRLOCK.resolve() != AIRLOCK:
        raise OSError("Airlock must be a local, physical directory")
    AIRLOCK.mkdir(parents=True, exist_ok=True)
    size = len(wav)
    count = 1
    with os.scandir(AIRLOCK) as entries:
        for entry in entries:
            size += entry.stat(follow_symlinks=False).st_size
            count += 1
            if count > settings.max_saved_files or size > settings.max_saved_bytes:
                break
    if count > settings.max_saved_files or size > settings.max_saved_bytes:
        raise HTTPException(507, "Airlock quota exceeded")
    path = AIRLOCK / f"{uuid4()}.wav"
    file = path.open("xb")
    try:
        with file:
            file.write(wav)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path.name


@render_api.post("/render", dependencies=[Depends(admit)])
async def render(request: Request):
    settings = request.app.state.settings
    worker = request.app.state.worker
    if request.query_params:
        raise HTTPException(400, "Render options belong in the request body")
    if not worker.alive:
        raise HTTPException(503, "Renderer unavailable")
    try:
        async with asyncio.timeout(15):
            data, options = await parse_request(request, settings)
    except TimeoutError:
        raise HTTPException(408, "Upload timed out") from None

    if options.response_mode == "json" and not (
        settings.max_saved_bytes and settings.max_saved_files
    ):
        raise HTTPException(403, "Airlock saves disabled")
    try:
        request.app.state.monitor.render_started(p.instrument_id for p in options.parts().values())
        wav, metrics = await asyncio.to_thread(worker.render, data, options)
    except InvalidRender as exc:
        raise HTTPException(422, str(exc)) from None
    except TimeoutError:
        raise HTTPException(504, "Render timed out") from None
    except WorkerUnavailable:
        raise HTTPException(503, "Renderer or instrument unavailable") from None
    finally:
        request.app.state.monitor.render_finished()

    if options.response_mode == "json":
        try:
            filename = await asyncio.to_thread(save_wav, wav, settings)
        except OSError:
            log.exception("Could not save audio to airlock")
            raise HTTPException(507, "Airlock unavailable") from None
        return {"filename": filename, "metrics": metrics}

    async def stream():
        view = memoryview(wav)
        for offset in range(0, len(view), CHUNK_SIZE):
            yield view[offset : offset + CHUNK_SIZE]

    return StreamingResponse(
        stream(),
        media_type="audio/wav",
        headers={
            "X-Audio-Metrics": json.dumps(metrics, separators=(",", ":"), allow_nan=False),
            "Content-Length": str(len(wav)),
            "Cache-Control": "no-store",
        },
    )


@app.websocket("/studio/projects/{pid}/listen")
async def listen(ws: WebSocket, pid: str):
    await preview.listen(ws, pid, refresh)


render_api.include_router(studio_router())
app.include_router(render_api)
