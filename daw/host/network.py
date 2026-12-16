"""Select the render listener and the address shared with a remote AI."""

import os
import socket
from contextlib import suppress
from ipaddress import IPv6Address, ip_address, ip_network

import click
from pydantic import HttpUrl

from daw.host.windows_network import Adapter, active_adapters

_PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


def _candidates(family):
    # Ask the OS for its preferred source address. UDP connect sends no data.
    target = "192.0.2.1" if family == socket.AF_INET else "2001:db8::1"
    with suppress(OSError), socket.socket(family, socket.SOCK_DGRAM) as probe:
        probe.connect((target, 9))
        yield probe.getsockname()[0]
    # A host-only network can work without a default route.
    with suppress(OSError):
        for info in socket.getaddrinfo(socket.gethostname(), None, family, socket.SOCK_STREAM):
            yield info[4][0]


def _available(host, family):
    address = ip_address(host)
    if any(address in network for network in _PRIVATE):
        with suppress(OSError), socket.socket(family) as probe:
            probe.bind((host, 0))
            return True
    return False


def _windows_lan():
    if os.name == "nt":
        with suppress(OSError):
            return active_adapters()
    return []


def private_adapters(family=socket.AF_INET) -> list[Adapter]:
    """Prefer physical LANs even when a VPN owns the default route."""
    if family == socket.AF_INET:
        adapters = [a for a in _windows_lan() if _available(a.ip, family)]
        if adapters:
            return sorted(
                adapters,
                key=lambda a: (
                    not (a.physical and a.lan),
                    not a.lan,
                    not a.gateway,
                    a.metric,
                ),
            )
    for host in _candidates(family):
        if _available(host, family):
            return [Adapter(host)]
    return []


def private_address(family=socket.AF_INET) -> str | None:
    adapters = private_adapters(family)
    return adapters[0].ip if adapters else None


def _remote(host: str) -> bool:
    host = host.strip("[]").lower().rstrip(".")
    try:
        address = ip_address(host)
    except ValueError:
        return (
            bool(host)
            and "*" not in host
            and host != "localhost"
            and not host.endswith(".localhost")
        )
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return not (
        address.is_loopback
        or address.is_unspecified
        or address.is_link_local
        or address.is_multicast
    )


def public_url(value: str) -> str:
    """Validate a configured base URL without reflecting credentials in CLI errors."""
    try:
        url = HttpUrl(value)
        if (
            url.host
            and _remote(url.host)
            and url.port
            and url.username is None
            and url.password is None
            and url.query is None
            and url.fragment is None
            and not (url.path or "").rstrip("/").endswith("/ai")
        ):
            return str(url).rstrip("/")
    except ValueError:
        pass
    raise click.BadParameter(
        "Use a remote HTTP(S) base URL without credentials, /ai, a query or a fragment."
    )


def listener_url(host: str, port: int, tls: bool) -> str:
    if host in ("0.0.0.0", "::"):
        host = private_address(socket.AF_INET if host == "0.0.0.0" else socket.AF_INET6) or ""
    if not _remote(host):
        return ""
    if ":" in host:
        host = f"[{host}]"
    return f"{'https' if tls else 'http'}://{host}:{port}"
