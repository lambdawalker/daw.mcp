"""Start the renderer and show an invitation only once the listener is ready."""

import sys
from pathlib import Path

import click
import uvicorn
from uvicorn.supervisors import ChangeReload

from ai_session import INVITE_SECONDS


def listener_url(host: str, port: int, tls: bool) -> str:
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    if ":" in host:
        host = f"[{host}]"
    return f"{'https' if tls else 'http'}://{host}:{port}"


class RendererServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets)
        from server import app

        if self.config.uds or self.config.fd is not None:
            print("Use POST /ai/invite through your HTTP gateway to get an AI link.", flush=True)
            return
        # Use the actual bound port, including when --port 0 was requested.
        port = self.servers[0].sockets[0].getsockname()[1]
        base = listener_url(self.config.host, port, self.config.is_ssl)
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
def main(**options):
    sys.path.insert(0, options.pop("app_dir"))
    if options["log_config"] is None:
        options.pop("log_config")
    options["headers"] = [header.split(":", 1) for header in options["headers"]]
    if options["lifespan"] == "off":
        raise click.UsageError("The renderer requires lifespan startup for authentication.")
    config = uvicorn.Config("server:launcher_app", factory=True, **options)
    server = RendererServer(config)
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
