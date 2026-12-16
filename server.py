"""Authenticated HTTP boundary. Start with one Uvicorn worker on a private interface."""

import asyncio
import base64
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from midi import InvalidRender
from models import CONFIG_FILE, RenderOptions, Settings, config_stamp, read_config
from worker import RenderWorker, WorkerUnavailable

AIRLOCK = Path(r"C:\MIDIAirlock\renders")
MAX_CONFIG = 64 * 1024
CHUNK_SIZE = 64 * 1024
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    token = os.environ.get("DAW_API_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise RuntimeError("Set DAW_API_TOKEN to a random URL-safe token of at least 32 characters")
    app.state.authorization = f"Bearer {token}".encode()
    app.state.settings = read_config()
    app.state.lock = asyncio.Lock()
    worker = await asyncio.to_thread(RenderWorker, app.state.settings)
    app.state.worker = worker
    try:
        yield
    finally:
        await asyncio.to_thread(app.state.worker.close)


async def authorize(request: Request):
    values = request.headers.getlist("authorization")
    if len(values) != 1 or not secrets.compare_digest(
        values[0].encode("latin-1"), request.app.state.authorization
    ):
        raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})

    # Check local changes before admitting a new render or exposing a catalog.
    # A bad edit must never leave a revoked alias accessible to the agent.
    state = request.app.state
    try:
        stamp = state.settings._source_stamp
        if stamp is None or stamp == config_stamp(CONFIG_FILE.stat()):
            return
        if state.lock.locked():
            raise HTTPException(429, "Configuration change pending", headers={"Retry-After": "1"})
        async with state.lock:
            settings = read_config()
            if state.worker.alive:
                await asyncio.to_thread(state.worker.configure, settings)
            else:
                state.worker = await asyncio.to_thread(RenderWorker, settings)
            state.settings = settings
    except (ValueError, OSError, EOFError, yaml.YAMLError, WorkerUnavailable):
        raise HTTPException(503, "Host configuration unavailable") from None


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
    dependencies=[Depends(authorize)],
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)


def launcher_app() -> FastAPI:
    """Provision a per-run token only for the run-server launchers."""
    if not os.environ.get("DAW_API_TOKEN"):
        token = secrets.token_urlsafe(32)
        os.environ["DAW_API_TOKEN"] = token
        print(f"DAW_API_TOKEN={token}", flush=True)
    return app


@app.get("/health")
async def health(request: Request):
    worker = request.app.state.worker
    loaded = [key for key, info in worker.catalog.items() if info["loaded"]] if worker.alive else []
    status = "ok" if len(loaded) == len(worker.catalog) else "degraded"
    return {
        "status": status if loaded else "unavailable",
        "sample_rate": request.app.state.settings.sample_rate,
        "loaded_instruments": loaded,
    }


@app.get("/instruments")
async def instruments(request: Request):
    worker = request.app.state.worker
    if not worker.alive:
        return {alias: {"loaded": False, "parameters": {}} for alias in worker.catalog}
    return worker.catalog


async def bounded_body(request: Request, limit: int) -> bytearray:
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch("[0-9]{1,18}", length):
            raise HTTPException(400, "Invalid content length")
        if int(length) > limit:
            raise HTTPException(413, "Request too large")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    return body


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def json_object(text: str) -> dict:
    value = json.loads(text, object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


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


@app.post("/render", dependencies=[Depends(admit)])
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
        wav, metrics = await asyncio.to_thread(worker.render, data, options)
    except InvalidRender as exc:
        raise HTTPException(422, str(exc)) from None
    except TimeoutError:
        raise HTTPException(504, "Render timed out") from None
    except WorkerUnavailable:
        raise HTTPException(503, "Renderer or instrument unavailable") from None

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
