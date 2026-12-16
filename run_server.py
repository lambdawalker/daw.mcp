"""Start the renderer and show an invitation only once the listener is ready."""

import asyncio
import logging
import secrets
import socket
import sys
import threading
import webbrowser
from contextlib import nullcontext
from pathlib import Path

import click
import uvicorn
from uvicorn.supervisors import ChangeReload

from admin import HOST, create_admin
from ai_session import INVITE_SECONDS
from host_status import HostStatus
from whitelist import Whitelist


def listener_url(host: str, port: int, tls: bool) -> str:
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    if ":" in host:
        host = f"[{host}]"
    return f"{'https' if tls else 'http'}://{host}:{port}"


class DashboardServer(uvicorn.Server):
    # The renderer owns signals for both listeners in the same event loop.
    def capture_signals(self):
        return nullcontext()


class RendererServer(uvicorn.Server):
    def __init__(self, config, admin_port, no_browser):
        super().__init__(config)
        self.admin_port = admin_port
        self.no_browser = no_browser

    async def serve(self, sockets=None):
        from server import app

        app.state.dashboard = HostStatus()
        with socket.socket() as sock:
            try:
                sock.bind((HOST, self.admin_port))
            except OSError as exc:
                raise click.ClickException(
                    f"Dashboard unavailable. Try --admin-port 0. {exc}"
                ) from exc
            port = sock.getsockname()[1]
            token = secrets.token_urlsafe(32)
            dashboard = create_admin(token, port, Whitelist(), app.state)
            config = uvicorn.Config(
                dashboard,
                host=HOST,
                port=port,
                proxy_headers=False,
                log_config=None,
                limit_concurrency=16,
                ws="none",
            )
            ui = DashboardServer(config)
            task = asyncio.create_task(ui.serve(sockets=[sock]))
            try:
                while not ui.started:
                    if task.done():
                        await task
                        raise click.ClickException("The dashboard did not start.")
                    await asyncio.sleep(0.01)
                url = f"http://{HOST}:{port}/#{token}"
                print(f"Private dashboard (do not share)  {url}", flush=True)
                if not self.no_browser:
                    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
                await super().serve(sockets)
            finally:
                ui.should_exit = True
                await task
                del app.state.dashboard

    async def startup(self, sockets=None):
        await super().startup(sockets)
        from server import app

        if self.config.uds or self.config.fd is not None:
            print("Use POST /ai/invite through your HTTP gateway to get an AI link.", flush=True)
            return
        # Use the actual bound port, including when --port 0 was requested.
        port = self.servers[0].sockets[0].getsockname()[1]
        base = listener_url(self.config.host, port, self.config.is_ssl)
        app.state.dashboard.address = base
        print(
            "To start a render session, send only the full URL below to a trusted AI\n"
            f"with HTTP access to this host. Use it once within {INVITE_SECONDS // 60} minutes.\n"
            "Keep DAW_API_TOKEN private.\n"
            f"{base}{app.state.access.invite()}",
            flush=True,
        )


# Reuse Uvicorn's option definitions so both shell launchers accept the same CLI.
@click.command(
    params=[p for p in uvicorn.main.params if p.name not in {"app", "factory"}],
    context_settings=uvicorn.main.context_settings,
)
@click.option(
    "--admin-port",
    type=click.IntRange(0, 65535),
    default=8766,
    show_default=True,
    help="Local dashboard port. Use 0 for an available port.",
)
@click.option(
    "--no-browser", is_flag=True, help="Print the private dashboard link without opening a browser."
)
def main(admin_port, no_browser, **options):
    sys.path.insert(0, options.pop("app_dir"))
    if options["log_config"] is None:
        options.pop("log_config")
    options["headers"] = [header.split(":", 1) for header in options["headers"]]
    if options["lifespan"] == "off":
        raise click.UsageError("The renderer requires lifespan startup for authentication.")
    config = uvicorn.Config("server:launcher_app", factory=True, **options)
    # Keep frequent local status polls out of the renderer's access log.
    logging.getLogger("uvicorn.access").addFilter(
        lambda record: (
            not (
                isinstance(record.args, tuple)
                and len(record.args) >= 3
                and record.args[2] == "/api/server"
            )
        )
    )
    server = RendererServer(config, admin_port, no_browser)
    try:
        if config.should_reload:
            with config.bind_socket() as sock:
                ChangeReload(config, target=server.run, sockets=[sock]).run()
        else:
            server.run()
    except KeyboardInterrupt:
        pass
    finally:
        if config.uds and server.started:
            Path(config.uds).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
