"""Interactive, loopback-only host administration. Never mounted on the render API."""

import asyncio
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, ValidationError

from models import MAX_INSTRUMENTS, Alias, LoadSelection, StrictModel
from server import load_instruments
from whitelist import MAX_MANUAL_CHECKS, Whitelist

HOST = "127.0.0.1"
UI = Path(__file__).resolve().with_name("admin_ui")


class Scan(StrictModel):
    full: bool = False


class PluginID(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{24}$")


class OpenEditor(PluginID):
    member: int | None = Field(default=None, ge=0)


class Selection(PluginID):
    alias: Alias


class Change(Selection):
    allow: bool


ParallelChecks = Annotated[int, Field(ge=1, le=MAX_MANUAL_CHECKS)]


class CheckLimit(StrictModel):
    parallel_checks: ParallelChecks | None


class LoadLimit(StrictModel):
    parallel_loads: ParallelChecks | None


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
        if any(
            error["loc"] in (("parallel_checks",), ("parallel_loads",)) for error in exc.errors()
        ):
            raise HTTPException(
                422, f"Choose Auto or a whole number from 1 to {MAX_MANUAL_CHECKS}."
            ) from None
        raise HTTPException(422, "Invalid scan, selection or instrument alias.") from None


def create_admin(token: str, port: int, library: Whitelist, state=None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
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
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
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
            raise HTTPException(500, "Cannot access config.yaml. Check host permissions.") from None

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
        return await run(library.set_parallel_loads, limit.parallel_loads)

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

    @app.get("/plugin_filters.js")
    def filters():
        return FileResponse(UI / "plugin_filters.js", media_type="text/javascript")

    @app.get("/plugin_catalog.js")
    def catalog():
        return FileResponse(UI / "plugin_catalog.js", media_type="text/javascript")

    @app.get("/plugin_catalog.json")
    def descriptions():
        return FileResponse(UI / "plugin_catalog.json", media_type="application/json")

    return app
