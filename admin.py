"""Interactive, loopback-only host administration. Never mounted on the render API."""

import argparse
import asyncio
import os
import secrets
import socket
import threading
import webbrowser
from contextlib import suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, ValidationError

from models import MAX_INSTRUMENTS, Alias, StrictModel
from whitelist import Whitelist

HOST = "127.0.0.1"
UI = Path(__file__).resolve().with_name("admin_ui")


class Scan(StrictModel):
    full: bool = False


class Selection(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{24}$")
    alias: Alias


class Change(Selection):
    allow: bool


class BulkEnable(StrictModel):
    items: list[Selection] = Field(min_length=1, max_length=MAX_INSTRUMENTS)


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
    except ValidationError:
        raise HTTPException(422, "Invalid scan, selection or instrument alias.") from None


def create_admin(token: str, port: int, library: Whitelist) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    authority = f"{HOST}:{port}"
    auth = f"Bearer {token}".encode()
    lock = threading.Lock()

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
                    {"detail": "Open the private link from the admin launcher."}, status_code=401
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

    def run(operation, *args):
        # Keep the lock in the worker thread if the browser disconnects mid-check.
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "A scan or change is already in progress.")
        try:
            return operation(*args)
        except OSError:
            raise HTTPException(500, "Cannot access config.yaml. Check host permissions.") from None
        finally:
            lock.release()

    @app.post("/api/scan")
    async def scan(request: Request):
        options = await payload(request, Scan)
        return await asyncio.to_thread(run, library.scan, options.full)

    @app.post("/api/whitelist")
    async def change(request: Request):
        edit = await payload(request, Change)
        return await asyncio.to_thread(run, library.change, edit.id, edit.allow, edit.alias)

    @app.post("/api/whitelist/enable")
    async def enable(request: Request):
        batch = await payload(request, BulkEnable, limit=8192)
        items = [(item.id, item.alias) for item in batch.items]
        return await asyncio.to_thread(run, library.enable_many, items)

    @app.get("/api/whitelist/progress")
    async def progress():
        # Read only the immutable progress snapshot while the admin lock is held.
        return library.checking

    @app.get("/")
    def index():
        return FileResponse(UI / "index.html")

    @app.get("/admin.css")
    def css():
        return FileResponse(UI / "admin.css", media_type="text/css")

    @app.get("/admin.js")
    def js():
        return FileResponse(UI / "admin.js", media_type="text/javascript")

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766, help="Use 0 for an available local port")
    parser.add_argument("--no-browser", action="store_true", help="Print a private link instead")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Port must be between 0 and 65535")
    os.environ.pop("DAW_API_TOKEN", None)
    token = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        try:
            sock.bind((HOST, args.port))
        except OSError as exc:
            parser.error(f"Could not start the dashboard. Try --port 0. {exc}")
        port = sock.getsockname()[1]
        sock.listen()
        # URL fragments never reach the server or its logs. A new token is
        # generated for each run and is unrelated to the VM's render credential.
        url = f"http://{HOST}:{port}/#{token}"
        app = create_admin(token, port, Whitelist())
        config = uvicorn.Config(
            app,
            host=HOST,
            port=port,
            proxy_headers=False,
            access_log=False,
            limit_concurrency=16,
            ws="none",
        )

        def launch():
            if args.no_browser or not webbrowser.open(url):
                print(f"Private admin link (do not share)  {url}", flush=True)

        threading.Thread(target=launch, daemon=True).start()
        with suppress(KeyboardInterrupt):
            uvicorn.Server(config).run(sockets=[sock])


if __name__ == "__main__":
    main()
