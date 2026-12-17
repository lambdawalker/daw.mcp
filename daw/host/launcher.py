"""Start the renderer and show an invitation only once the listener is ready."""

import asyncio
import logging
import secrets
import socket
import sys
import threading
import webbrowser
from contextlib import nullcontext
from ipaddress import ip_address
from pathlib import Path

import click
import uvicorn
import yaml
from uvicorn.supervisors import ChangeReload

from daw.api.admin import HOST, create_admin
from daw.api.ai_session import INVITE_SECONDS
from daw.config.files import migrate_config
from daw.config.store import SettingsStore
from daw.host.network import listener_url, private_adapters, public_url
from daw.host.status import HostStatus
from daw.plugins.whitelist import Whitelist


class DashboardServer(uvicorn.Server):
    # The renderer owns signals for both listeners in the same event loop.
    def capture_signals(self):
        return nullcontext()


class RendererServer(uvicorn.Server):
    def __init__(self, config, admin_port, no_browser, public_url, adapter_name):
        super().__init__(config)
        self.admin_port = admin_port
        self.no_browser = no_browser
        self.public_url = public_url
        self.adapter_name = adapter_name

    async def serve(self, sockets=None):
        from daw.api.server import app

        app.state.dashboard = HostStatus()
        app.state.dashboard.adapter = self.adapter_name
        with socket.socket() as sock:
            try:
                sock.bind((HOST, self.admin_port))
            except OSError as exc:
                raise click.ClickException(
                    f"Dashboard unavailable. Try --admin-port 0. {exc}"
                ) from exc
            port = sock.getsockname()[1]
            token = secrets.token_urlsafe(32)
            try:
                if migrate_config():
                    click.echo(
                        "Moved the library to instruments.yaml. Original saved in config.yaml.bak."
                    )
            except (OSError, ValueError, yaml.YAMLError) as exc:
                raise click.ClickException(f"Check config.yaml before startup. {exc}") from exc
            settings = SettingsStore()
            app.state.library = Whitelist(host_settings=settings.read)
            dashboard = create_admin(token, port, app.state.library, app.state, settings=settings)
            config = uvicorn.Config(
                dashboard,
                host=HOST,
                port=port,
                proxy_headers=False,
                log_config=None,
                limit_concurrency=16,
                ws="websockets-sansio",
                ws_max_size=8192,
                ws_per_message_deflate=False,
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
                del app.state.library
                del app.state.dashboard

    async def startup(self, sockets=None):
        await super().startup(sockets)
        from daw.api.server import app

        base = self.public_url
        if not base and not self.config.uds and self.config.fd is None:
            # Use the actual port, including when --port 0 was requested.
            address, port = self.servers[0].sockets[0].getsockname()[:2]
            if not ip_address(address).is_loopback:
                base = await asyncio.to_thread(
                    listener_url, self.config.host, port, self.config.is_ssl
                )
        if not base:
            app.state.dashboard.invite_error = (
                "No remote AI link. Restart with --host <LAN IP> or --public-url <gateway URL>."
            )
            print(app.state.dashboard.invite_error, flush=True)
            return
        app.state.dashboard.address = base
        print(f"Test on the AI computer (no token needed)  {base}/ai", flush=True)
        print(
            "To start a session, send only the full URL below to a trusted AI\n"
            f"with HTTP access to this host. Use it once within {INVITE_SECONDS // 60} minutes.\n"
            "The AI can create and edit shared Studio projects, browse scanned plugins\n"
            "and stream or analyze shared audio with the Python client at /ai/client.zip.\n"
            "Keep DAW_API_TOKEN private.\n"
            f"{base}{app.state.access.invite()}",
            flush=True,
        )


# Reuse Uvicorn's option definitions so both shell launchers accept the same CLI.
@click.command(
    params=[p for p in uvicorn.main.params if p.name not in {"app", "factory", "host"}],
    context_settings=uvicorn.main.context_settings,
)
@click.option(
    "--host",
    default="auto",
    envvar="DAW_HOST",
    show_envvar=True,
    show_default=True,
    help="Render API bind address. Auto prefers physical Wi-Fi and Ethernet on Windows.",
)
@click.option(
    "--public-url",
    type=public_url,
    envvar="DAW_PUBLIC_URL",
    show_envvar=True,
    metavar="URL",
    help="Base URL reachable by the AI, including any gateway port and path prefix.",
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
def main(admin_port, no_browser, public_url, **options):
    sys.path.insert(0, options.pop("app_dir"))
    adapter_name = ""
    if options["host"] == "auto":
        adapters = private_adapters()
        options["host"] = adapters[0].ip if adapters else HOST
        if adapters:
            adapter_name = adapters[0].name
            click.echo(f"Render network  {adapters[0].ip}  {adapter_name}".rstrip())
            for other in adapters[1:]:
                click.echo(f"Alternative  --host {other.ip}  {other.name}".rstrip())
    if options["log_config"] is None:
        options.pop("log_config")
    options["headers"] = [header.split(":", 1) for header in options["headers"]]
    if options["lifespan"] == "off":
        raise click.UsageError("The renderer requires lifespan startup for authentication.")
    options["ws_max_size"] = min(8192, options["ws_max_size"])
    options["ws_per_message_deflate"] = False
    config = uvicorn.Config("daw.api.server:launcher_app", factory=True, **options)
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
    server = RendererServer(config, admin_port, no_browser, public_url, adapter_name)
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
