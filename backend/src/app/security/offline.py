"""OFFLINE_MODE: this process opens no connection outside the machine (audit of 27-11-2026, item 39).

For the demo server of the browser tests (tools/e2e/demo_server.sh) and for rehearsals: the dead HTTP(S)_PROXY it used to rely on
only stops `requests` and `urllib`; aiohttp ignores it (Nominatim, charge and fuel stations, PVPC, the shared catalogue), and paho
or smtplib open their own sockets. Here the name lookup and the connect of Python's `socket` module refuse every host that is not
loopback (or the database's own host), so each of those calls fails the way it fails without internet, and the log says which host
was refused (once per host).

uvloop resolves and connects in C, past these checks: `install` is called from `config.py` at import time and
`require_stdlib_loop` from the app's start-up, which refuses to run on uvloop (start uvicorn with `--loop asyncio` or
`UVICORN_LOOP=asyncio`) rather than run without the guard.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Any, Iterable, Set

_LOGGER = logging.getLogger(__name__)
_LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
_allowed_names: Set[str] = set()
refused: Set[str] = set()                     # every host refused so far (tests and the log)
_installed = False


def _host_text(host: Any) -> str:
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    return str(host).strip().strip("[]").split("%", 1)[0].rstrip(".").lower()


def is_allowed(host: Any) -> bool:
    """Loopback (by name or address), the hosts given to `install`, or no host at all (a passive lookup: the machine itself)."""
    if host is None:
        return True
    name = _host_text(host)
    if not name or name in _LOOPBACK_NAMES or name in _allowed_names:
        return True
    try:
        addr = ipaddress.ip_address(name)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback or addr.is_unspecified


def _refuse(host: Any) -> None:
    name = _host_text(host)
    if name not in refused:
        refused.add(name)
        _LOGGER.warning("OFFLINE_MODE: refused a connection to %s", name)


def install(allowed_hosts: Iterable[str] = ()) -> None:
    """Wraps `socket.getaddrinfo`, `gethostbyname(_ex)`, `create_connection` and `socket.connect(_ex)` for the whole process."""
    global _installed
    _allowed_names.update(_host_text(h) for h in allowed_hosts if h)
    if _installed:
        return
    _installed = True
    real_getaddrinfo, real_gethostbyname, real_gethostbyname_ex = socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def getaddrinfo(host, *args, **kwargs):
        if not is_allowed(host):
            _refuse(host)
            raise socket.gaierror(socket.EAI_NONAME, "OFFLINE_MODE: no connections outside this machine")
        infos = real_getaddrinfo(host, *args, **kwargs)
        if host is not None and _host_text(host) in _allowed_names:
            # the database's name («db» in Docker) leads to an address of Docker's network: that address may be connected to
            # (item 43 rehearsal, 29-11-2026: without this the app refused its own database and never started)
            _allowed_names.update(_host_text(info[4][0]) for info in infos)
        return infos

    def gethostbyname(host):
        if not is_allowed(host):
            _refuse(host)
            raise socket.gaierror(socket.EAI_NONAME, "OFFLINE_MODE: no connections outside this machine")
        address = real_gethostbyname(host)
        if _host_text(host) in _allowed_names:
            _allowed_names.add(_host_text(address))
        return address

    def gethostbyname_ex(host):
        if not is_allowed(host):
            _refuse(host)
            raise socket.gaierror(socket.EAI_NONAME, "OFFLINE_MODE: no connections outside this machine")
        return real_gethostbyname_ex(host)

    def _check(sock: socket.socket, address: Any) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and not is_allowed(address[0]):
            _refuse(address[0])
            raise ConnectionRefusedError(111, "OFFLINE_MODE: no connections outside this machine")

    def connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        try:
            _check(self, address)
        except ConnectionRefusedError:
            return 111
        return real_connect_ex(self, address)

    socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex = getaddrinfo, gethostbyname, gethostbyname_ex
    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    _LOGGER.warning("OFFLINE_MODE: this process makes no connection outside this machine")


def require_stdlib_loop() -> None:
    """Fails the start-up if the running loop is not asyncio's own: uvloop would go past the guard."""
    loop = asyncio.get_running_loop()
    if not type(loop).__module__.startswith("asyncio"):
        raise RuntimeError("OFFLINE_MODE needs asyncio's own event loop: start uvicorn with --loop asyncio (or UVICORN_LOOP=asyncio)")
