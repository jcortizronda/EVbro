"""Where the server may be sent by something a user typed (a webhook, a push endpoint, a Traccar or MQTT server).

The server makes those connections itself, from inside its own network: without a check, an account could use it to reach what
sits next to it (the router, a NAS, the host's other services). A self-hosted EVbro *wants* its LAN (Traccar and the MQTT broker
usually live there); a server shared with other people does not.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import aiohttp
from aiohttp.abc import AbstractResolver

from app.config import settings


def inside_address(ip_text: str) -> bool:
    """Whether an address belongs to the server's own surroundings: loopback, private and shared ranges, link-local/metadata…"""
    ip = ipaddress.ip_address(ip_text.split("%", 1)[0])
    mapped = getattr(ip, "ipv4_mapped", None)           # ::ffff:192.168.1.1 is 192.168.1.1
    if mapped is not None:
        ip = mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified
            or not ip.is_global)                        # `is_global` also leaves out 100.64.0.0/10 (shared address space)


def host_points_inside(hostname: str, port: int) -> Optional[bool]:
    """True when `hostname` resolves to an address inside the server's network, False when all are public, None when it does not resolve."""
    try:
        infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except OSError:
        return None
    return any(inside_address(info[4][0]) for info in infos)


PUBLIC_ONLY_MESSAGE = "Este servidor de EVbro solo admite direcciones públicas, no las de una red local."


def private_links_ok(owner_id: Optional[int]) -> bool:
    """Whether a manager's own servers (Traccar, MQTT broker) may sit on a private address: everybody's with `ALLOW_PRIVATE_LINKS`,
    otherwise only the managers listed in `PRIVATE_LINKS_MANAGERS` (the operator's own account on a shared server)."""
    if settings.ALLOW_PRIVATE_LINKS:
        return True
    if owner_id is None:
        return False
    listed = {item.strip() for item in (settings.PRIVATE_LINKS_MANAGERS or "").split(",")}
    return str(owner_id) in listed


def private_link_problem(hostname: Optional[str], port: int, owner_id: Optional[int] = None) -> Optional[str]:
    """Why a manager's own server (Traccar, MQTT broker) must not be used, or None. Only when `private_links_ok` says no: then the
    name must resolve, and only to public addresses. It is checked when the link is saved or tried **and again on every connection**
    (a name can change where it points)."""
    if private_links_ok(owner_id):
        return None
    inside = host_points_inside((hostname or "").strip().strip("[]"), port) if hostname else None
    if inside is None:
        return "No se pudo resolver el nombre del servidor."
    if inside:
        return PUBLIC_ONLY_MESSAGE
    return None


def url_host_port(url: str) -> tuple[Optional[str], int]:
    """Host and port a URL really goes to (whatever was typed around them)."""
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return None, 0
    return parsed.hostname, port or (443 if parsed.scheme == "https" else 80)


class InsideAddress(aiohttp.ClientConnectionError):
    """A name that resolved, at connection time, to an address inside the server's network."""


class PublicOnlyResolver(AbstractResolver):
    """Name resolution for aiohttp that checks the addresses it hands out (security audit of 27-11-2026, M5).

    Checking a URL with `host_points_inside` and then letting aiohttp resolve the name again to connect leaves a gap: a name of one's
    own can answer a public address to the check and an internal one to the connection. With this resolver the name is resolved
    once, every address is checked, and aiohttp connects to exactly those (TLS still uses the original name)."""

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_UNSPEC) -> List[Dict[str, Any]]:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, family=family)
        except OSError as ex:                       # aiohttp turns it into its own DNS error
            raise OSError(f"No se pudo resolver {host}") from ex
        out: List[Dict[str, Any]] = []
        for fam, _type, proto, _canon, sockaddr in infos:
            address = sockaddr[0]
            if inside_address(address):
                raise InsideAddress(f"{host} apunta a una dirección interna")
            out.append({"hostname": host, "host": address, "port": sockaddr[1], "family": fam, "proto": proto,
                        "flags": socket.AI_NUMERICHOST | socket.AI_NUMERICSERV})
        if not out:
            raise OSError(f"No se pudo resolver {host}")
        return out

    async def close(self) -> None:
        return None


class InsideAddressError(OSError):
    """A name that resolved, when a plain socket was about to connect, to an address inside the server's network."""


def connect_public(host: str, port: int, timeout: Optional[float] = None, source_address: Optional[tuple] = None) -> socket.socket:
    """`socket.create_connection` for a connection a user chose on a server that only admits public addresses: what
    `PublicOnlyResolver` does for aiohttp, for the libraries that open their own socket (paho; security audit of 27-11-2026, M5).

    The name is resolved ONCE, every address it gives is checked, and the socket connects to those very addresses: checking the
    name first and then handing it to `socket.create_connection` resolves it a second time, and a name of one's own can answer a
    public address to the check and an internal one to the connection. The caller keeps the name for TLS. BLOCKING."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"{host} does not resolve")
    for info in infos:
        if inside_address(info[4][0]):
            raise InsideAddressError(f"{host} resolves to an address inside the server's network")
    last_error: Optional[OSError] = None
    for family, kind, proto, _canon, sockaddr in infos:
        sock = None
        try:
            sock = socket.socket(family, kind, proto)
            if timeout is not None:
                sock.settimeout(timeout)
            if source_address and (source_address[0] or source_address[1]):
                sock.bind(source_address)
            sock.connect(sockaddr)                  # a numeric address: nothing is looked up again
            return sock
        except OSError as ex:
            last_error = ex
            if sock is not None:
                sock.close()
    raise last_error or OSError(f"could not connect to {host}")


def guarded_connector(private_ok: bool, **kwargs: Any) -> aiohttp.TCPConnector:
    """A connector for a connection a user chose: the usual one when internal addresses are allowed, otherwise one that only ever
    connects to the public addresses it has just checked (no second lookup)."""
    if private_ok:
        return aiohttp.TCPConnector(**kwargs)
    return aiohttp.TCPConnector(resolver=PublicOnlyResolver(), **kwargs)
