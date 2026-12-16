"""Read active IPv4 adapters through the Windows IP Helper API without starting a shell."""

import ctypes as c
import socket
from dataclasses import dataclass


@dataclass(frozen=True)
class Adapter:
    ip: str
    name: str = ""
    physical: bool = False
    lan: bool = False
    gateway: bool = False
    metric: int = 0


# Layouts from the Windows SDK (iptypes.h and netioapi.h). GetAdaptersAddresses
# supplies the linked list, so only the prefixes we read are needed here.
U32 = c.c_uint32
Ptr = c.c_void_p


class _SocketAddress(c.Structure):
    _fields_ = [("sockaddr", Ptr), ("length", c.c_int)]


class _Unicast(c.Structure):
    pass


_Unicast._fields_ = [
    ("header", c.c_uint64),
    ("next", c.POINTER(_Unicast)),
    ("address", _SocketAddress),
    ("origins", U32 * 2),
    ("dad_state", U32),
]


class _Adapter(c.Structure):
    pass


_Adapter._fields_ = [
    ("length", U32),
    ("index", U32),
    ("next", c.POINTER(_Adapter)),
    ("id", Ptr),
    ("unicast", c.POINTER(_Unicast)),
    ("anycast_multicast_dns_suffix", Ptr * 4),
    ("description", Ptr),
    ("name", c.c_wchar_p),
    ("mac", c.c_ubyte * 8),
    ("mac_length_flags_mtu", U32 * 3),
    ("if_type", U32),
    ("status", U32),
    ("ipv6_index_zones", U32 * 17),
    ("prefix", Ptr),
    ("speeds", c.c_uint64 * 2),
    ("wins", Ptr),
    ("gateway", Ptr),
    ("metric", U32),
]


class _Interface(c.Structure):
    # GetIfEntry2 fills a complete MIB_IF_ROW2 in caller-owned memory.
    _fields_ = [
        ("luid", c.c_uint64),
        ("index", U32),
        ("guid", c.c_ubyte * 16),
        ("alias", c.c_wchar * 257),
        ("description", c.c_wchar * 257),
        ("address_length", U32),
        ("addresses", c.c_ubyte * 64),
        ("mtu", U32),
        ("type", U32),
        ("tunnel", U32),
        ("media", U32),
        ("physical_medium", U32),
        ("access", U32),
        ("direction", U32),
        ("flags", c.c_ubyte),
        ("statuses", U32 * 3),
        ("network_guid", c.c_ubyte * 16),
        ("connection_type", U32),
        ("speeds_and_counters", c.c_uint64 * 20),
    ]


def active_adapters() -> list[Adapter]:
    api = c.WinDLL("iphlpapi.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    api.GetAdaptersAddresses.argtypes = [U32, U32, Ptr, Ptr, c.POINTER(U32)]
    api.GetAdaptersAddresses.restype = U32
    api.GetIfEntry2.argtypes = [c.POINTER(_Interface)]
    api.GetIfEntry2.restype = U32
    size = U32(15 * 1024)
    for _ in range(3):
        buffer = c.create_string_buffer(size.value)
        # Skip anycast, multicast and DNS records. Include gateway addresses.
        result = api.GetAdaptersAddresses(socket.AF_INET, 0x8E, None, buffer, c.byref(size))
        if result != 111:  # ERROR_BUFFER_OVERFLOW after an interface change
            break
    if result:
        raise c.WinError(result)

    adapters = []
    current = c.cast(buffer, c.POINTER(_Adapter))
    while current:
        adapter = current.contents
        current = adapter.next
        if adapter.status != 1 or adapter.if_type == 24:  # up, excluding loopback
            continue
        row = _Interface(index=adapter.index)
        physical = api.GetIfEntry2(c.byref(row)) == 0 and bool(row.flags & 1)
        entry = adapter.unicast
        while entry:
            address = entry.contents
            entry = address.next
            ip = address.address
            if address.dad_state != 4 or not ip.sockaddr or ip.length < 8:
                continue  # Only preferred unicast IPv4 addresses are usable.
            adapters.append(
                Adapter(
                    ip=socket.inet_ntoa(c.string_at(ip.sockaddr + 4, 4)),
                    name=adapter.name or "",
                    physical=physical,
                    lan=adapter.if_type in (6, 71),  # Ethernet, IEEE 802.11
                    gateway=bool(adapter.gateway),
                    metric=adapter.metric,
                )
            )
    return adapters
