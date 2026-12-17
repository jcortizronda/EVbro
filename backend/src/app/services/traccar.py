"""Positions from a Traccar Server (the car has its own GPS tracker reporting to Traccar).

Follows the Home Assistant `traccar_server` integration: one API token per server (Traccar's "account token"), REST only to
validate and to seed (`GET /api/server`, `/api/devices`, `/api/positions`) and a WebSocket (`/api/socket`) for live positions:
Traccar PUSHES every new fix over it, there is no polling. The WebSocket only accepts a session cookie, so the client first
calls `GET /api/session?token=…` (as pytraccar does) and closes the session afterwards.

`TraccarHub` keeps one subscription per server (several cars on the same Traccar share it), maps Traccar `deviceId` to the car
and hands each fix to `gps_positions.handle_fix` (store, map, drives). It reconnects with a growing delay and records the
last error on the link so the car sheet can show it.
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import logging
import math
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import aiohttp
from sqlalchemy import select

from app import entitlements
from app.config import settings
from app.db.models import TraccarLink, Vehicle
from app.db.session import async_session_factory
from app.security.netguard import guarded_connector, private_link_problem, private_links_ok, url_host_port
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)
KNOTS_TO_KMH = 1.852
RECONNECT_DELAYS = (10, 30, 60, 120, 300)
SWEEP_EVERY_S = 60                      # how often the GPS-built trips of silent trackers are checked


# The one thing a manager is told when the conversation with a Traccar server fails. The test of a link used to answer what it
# found («rechaza el token (401)», «respondió 404 a /server», aiohttp's text with host and port): pointed at any address, it told
# a manager which machines, ports and paths exist on the server's network (security audit of 27-11-2026, M8).
GENERIC_FAILURE = "No se pudo conectar con Traccar. Revisa el servidor, el puerto y el token."
MAX_ANSWER_BYTES = 8 * 1024 * 1024        # a server with thousands of devices answers well under this; nothing is read beyond it


class TraccarError(Exception):
    """A failure talking to a Traccar server. `str()` is what the manager may read: `GENERIC_FAILURE`, or the sentence of
    `netguard` when the address itself is not admitted (`public`: it says nothing about what is at that address). What really
    happened is in `detail`, for the server log only."""

    def __init__(self, detail: str, public: Optional[str] = None) -> None:
        super().__init__(public or GENERIC_FAILURE)
        self.detail = detail


@dataclasses.dataclass
class Fix:
    device_id: int
    timestamp: datetime.datetime          # naive UTC (Traccar's fixTime)
    latitude: float
    longitude: float
    altitude: Optional[float] = None
    speed_kmh: Optional[float] = None
    course: Optional[float] = None
    accuracy_m: Optional[float] = None
    ignition: Optional[bool] = None
    motion: Optional[bool] = None
    battery_pct: Optional[float] = None
    traccar_id: Optional[int] = None


def _when(value: Any) -> datetime.datetime:
    try:
        ts = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return ts.astimezone(datetime.timezone.utc).replace(tzinfo=None) if ts.tzinfo else ts
    except (TypeError, ValueError):
        return utcnow()


def parse_position(p: Dict[str, Any]) -> Optional[Fix]:
    """A Traccar `Position` object (REST or WebSocket) → Fix. Speed comes in knots; `attributes` carries ignition/motion/battery."""
    try:
        lat, lon = float(p["latitude"]), float(p["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
    speed = _number(p.get("speed"))
    battery = attrs.get("batteryLevel", attrs.get("battery"))
    try:
        return Fix(device_id=int(p.get("deviceId") or 0), timestamp=_when(p.get("fixTime") or p.get("deviceTime") or p.get("serverTime")),
                   latitude=lat, longitude=lon, altitude=_number(p.get("altitude")),
                   speed_kmh=round(float(speed) * KNOTS_TO_KMH, 1) if speed is not None else None, course=_number(p.get("course")),
                   accuracy_m=_number(p.get("accuracy")), ignition=_flag(attrs.get("ignition")), motion=_flag(attrs.get("motion")),
                   battery_pct=_number(battery), traccar_id=p.get("id") if isinstance(p.get("id"), int) else None)
    except (TypeError, ValueError, OverflowError):      # a server we do not control: a malformed position is skipped, not a crash
        return None


def _number(value: Any) -> Optional[float]:
    """A finite number from an answer, or None (also for a text, a list, NaN…)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _flag(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def base_url(host: str, port: Optional[int], use_ssl: bool) -> str:
    host = (host or "").strip().rstrip("/")
    if host.startswith(("http://", "https://")):           # a full URL pasted in: respect it
        return host + "/api"
    return f"{'https' if use_ssl else 'http'}://{host}:{port or 8082}/api"


class TraccarClient:
    """The few calls EVbro needs, with the token as `Authorization: Bearer` (REST) or as a session (WebSocket)."""

    def __init__(self, host: str, token: str, port: Optional[int] = None, use_ssl: bool = False, verify_ssl: bool = True,
                 owner_id: Optional[int] = None) -> None:
        self.base = base_url(host, port, use_ssl)
        self.token = token
        self.verify_ssl = verify_ssl
        self.owner_id = owner_id                        # the manager whose link this is: private_links_ok decides by them

    def _session(self) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(headers={"Authorization": f"Bearer {self.token}"}, connector=guarded_connector(private_links_ok(self.owner_id), ssl=self.verify_ssl),
                                     timeout=aiohttp.ClientTimeout(total=20))

    async def _guard(self) -> None:
        """On a server shared with other people (`ALLOW_PRIVATE_LINKS=false`) the Traccar server must be a public address. Checked
        on every connection: the name may point somewhere else by now."""
        problem = await asyncio.to_thread(private_link_problem, *url_host_port(self.base), self.owner_id)
        if problem:
            raise TraccarError(problem, public=problem)

    @property
    def _follow(self) -> bool:
        return settings.ALLOW_PRIVATE_LINKS                    # a redirect could lead back inside: not followed on a shared server

    def _clean(self, ex: BaseException) -> str:
        """An exception for the log: its kind and text, never the token (aiohttp names the URL, and the session call carries it)."""
        text = f"{type(ex).__name__}: {ex}"
        return (text.replace(self.token, "<token>") if self.token else text)[:300]

    async def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        """One GET that returns the parsed JSON. Whatever goes wrong (no connection, a refusal, an answer that is not JSON or is
        too long) is a `TraccarError`: the caller never gets a raw exception from a server nobody here controls (audit, E12)."""
        await self._guard()
        try:
            async with self._session() as s, s.get(self.base + path, params=params, allow_redirects=self._follow) as r:
                if r.status == 401:
                    raise TraccarError(f"the server refuses the token (401) on {path}")
                if not 200 <= r.status < 300:                  # also a redirect that is not followed on a shared server
                    raise TraccarError(f"the server answered {r.status} to {path}")
                body = await r.content.read(MAX_ANSWER_BYTES + 1)
                if len(body) > MAX_ANSWER_BYTES:
                    raise TraccarError(f"the answer to {path} is longer than {MAX_ANSWER_BYTES} bytes")
                return json.loads(body.decode("utf-8"))
        except aiohttp.ClientError as ex:
            raise TraccarError(self._clean(ex)) from ex
        except asyncio.TimeoutError as ex:
            raise TraccarError(f"no answer to {path} in time") from ex
        except (ValueError, RecursionError) as ex:             # not JSON, not UTF-8 or nested without end: not a Traccar server
            raise TraccarError(f"the answer to {path} is not JSON ({type(ex).__name__})") from ex

    async def get_server(self) -> Dict[str, Any]:
        server = await self._get("/server")
        if not isinstance(server, dict):
            raise TraccarError(f"/server answered a {type(server).__name__}, not an object")
        return server

    async def get_devices(self) -> List[Dict[str, Any]]:
        devices = await self._get("/devices")
        if not isinstance(devices, list):
            raise TraccarError(f"/devices answered a {type(devices).__name__}, not a list")
        return [d for d in devices if isinstance(d, dict)]

    async def get_positions(self) -> List[Fix]:
        positions = await self._get("/positions")
        if not isinstance(positions, list):
            raise TraccarError(f"/positions answered a {type(positions).__name__}, not a list")
        return [f for f in (parse_position(p) for p in positions if isinstance(p, dict)) if f]

    async def subscribe(self, on_positions: Callable[[List[Fix]], Awaitable[None]], stop: asyncio.Event) -> None:
        """Open the WebSocket and deliver every batch of positions until `stop` is set or the connection drops (raises)."""
        await self._guard()
        # `unsafe=True`: the default jar drops the cookies of a server reached by its IP address, and a Traccar on the home network
        # is usually written as one, so the socket went without the session and was refused. The jar lives only in this session.
        async with aiohttp.ClientSession(connector=guarded_connector(private_links_ok(self.owner_id), ssl=self.verify_ssl),
                                         cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            async with s.get(self.base + "/session", params={"token": self.token}, allow_redirects=self._follow) as r:        # cookie session for the socket
                if r.status != 200:
                    raise TraccarError(f"the server refuses the token for the session ({r.status})")
            try:
                async with s.ws_connect(self.base + "/socket", heartbeat=120) as ws:
                    while not stop.is_set():
                        try:
                            msg = await asyncio.wait_for(ws.receive(), timeout=5)
                        except asyncio.TimeoutError:
                            continue
                        if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.ERROR):
                            raise TraccarError("the server closed the connection")
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        try:
                            data = msg.json()
                        except ValueError:
                            continue
                        positions = data.get("positions") if isinstance(data, dict) else None
                        fixes = [f for f in (parse_position(p) for p in positions if isinstance(p, dict)) if f] if isinstance(positions, list) else []
                        if fixes:
                            await on_positions(fixes)
            finally:
                try:
                    await s.delete(self.base + "/session")
                except Exception:                              # noqa: BLE001 — best effort
                    pass


ServerKey = Tuple[str, str, bool, Optional[int]]      # base url, token, verify_ssl, manager (whose network rules apply)


class TraccarHub:
    """One WebSocket per Traccar server; fixes routed to cars by deviceId."""
    _instance: Optional["TraccarHub"] = None

    def __init__(self) -> None:
        self._tasks: Dict[ServerKey, asyncio.Task] = {}
        self._stops: Dict[ServerKey, asyncio.Event] = {}
        self._routes: Dict[ServerKey, Dict[int, str]] = {}         # device id → vin
        self._status: Dict[str, Dict[str, Any]] = {}                # vin → {"connected": bool, "error": str|None}
        self._running = False
        self._linked: set = set()                                   # the cars followed since the last reload
        self._sweeper: Optional[asyncio.Task] = None

    @classmethod
    def get_instance(cls) -> "TraccarHub":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def status(self, vin: str) -> Dict[str, Any]:
        return self._status.get(vin, {"connected": False, "error": None})

    async def start(self) -> None:
        self._running = True
        await self.reload()

    async def stop(self) -> None:
        self._running = False
        for ev in self._stops.values():
            ev.set()
        for t in list(self._tasks.values()):
            t.cancel()
        if self._sweeper is not None:
            self._sweeper.cancel()
        await asyncio.gather(*self._tasks.values(), *([self._sweeper] if self._sweeper else []), return_exceptions=True)
        self._sweeper = None
        self._tasks.clear()
        self._stops.clear()
        self._routes.clear()

    async def reload(self) -> None:
        """Re-read the enabled links and (re)start one subscription per distinct server."""
        running = self._running
        await self.stop()
        self._running = running
        if not running:
            return
        rows = await self._allowed_links()
        self._linked = {link.vin for link, _vehicle in rows}
        for link, vehicle in rows:
            key: ServerKey = (base_url(link.host, link.port, link.use_ssl), link.api_token or "", bool(link.verify_ssl), vehicle.owner_id)
            self._routes.setdefault(key, {})[int(link.device_id)] = link.vin
            self._status[link.vin] = {"connected": False, "error": None}
        for key, devices in self._routes.items():
            self._stops[key] = asyncio.Event()
            self._tasks[key] = asyncio.create_task(self._run(key, devices))
        if rows:
            _LOGGER.info("Traccar: %d server(s), %d car(s).", len(self._routes), len(rows))
        if any(link.build_trips for link, _vehicle in rows):
            self._sweeper = asyncio.create_task(self._sweep())

    @staticmethod
    async def _allowed_links() -> list:
        """The enabled links of the cars whose account may use its own connections (`entitlements`: everybody, unless the
        installation has a rule)."""
        async with async_session_factory() as session:
            rows = (await session.execute(
                select(TraccarLink, Vehicle).join(Vehicle, Vehicle.vin == TraccarLink.vin).where(TraccarLink.enabled.is_(True)))).all()
        return [(link, vehicle) for link, vehicle in rows if await entitlements.owner_allowed(vehicle.owner_id, "integrations")]

    async def forget_vehicles(self, vins: List[str]) -> None:
        """Cars deleted (data review of 01-12-2026, D4): their subscriptions are dropped now, not at the next reload. Their links
        went with them, so a reload follows the remaining cars only; nothing is restarted when none of them was followed."""
        followed = any(vin in self._linked for vin in vins)
        for vin in vins:
            self._status.pop(vin, None)
        if followed:
            await self.reload()

    async def sync_allowed(self) -> None:
        """Restarts the subscriptions only when the set of cars that may be followed has changed."""
        if self._running and {link.vin for link, _vehicle in await self._allowed_links()} != self._linked:
            await self.reload()

    async def _sweep(self) -> None:
        """Every minute: close the GPS-built drives whose tracker fell asleep after parking (gps_positions.close_silent_drives)."""
        from app.services import gps_positions
        while True:
            await asyncio.sleep(SWEEP_EVERY_S)
            try:
                async with async_session_factory() as session:
                    await gps_positions.close_silent_drives(session)
            except asyncio.CancelledError:
                raise
            except Exception as ex:                                 # noqa: BLE001 — logged, tried again next minute
                _LOGGER.warning("Traccar: closing silent trips failed: %s", ex)

    def _set_status(self, vins, connected: bool, error: Optional[str]) -> None:
        for vin in vins:
            self._status[vin] = {"connected": connected, "error": error}

    async def _run(self, key: ServerKey, devices: Dict[int, str]) -> None:
        base, token, verify, owner_id = key
        client = TraccarClient(base[: -len("/api")], token, verify_ssl=verify, owner_id=owner_id)
        stop = self._stops[key]
        attempt = 0
        while not stop.is_set():
            try:
                seed = await client.get_positions()                 # the last known fix of every device, before the live feed
                await self._deliver(devices, [f for f in seed if f.device_id in devices])
                self._set_status(devices.values(), True, None)
                attempt = 0
                await client.subscribe(lambda fixes: self._deliver(devices, [f for f in fixes if f.device_id in devices]), stop)
            except asyncio.CancelledError:
                raise
            except Exception as ex:                                 # noqa: BLE001 — logged, retried
                # The car sheet shows one generic sentence (or netguard's, when the address is not admitted); what the server
                # answered stays in this log: shown to the manager, it mapped the server's network as the test did (audit, M8)
                message = ex.detail if isinstance(ex, TraccarError) else client._clean(ex)
                self._set_status(devices.values(), False, str(ex) if isinstance(ex, TraccarError) else GENERIC_FAILURE)
                # The server closing a live feed now and then is normal and the next attempt brings it back: a warning only when
                # reconnecting fails too. It is the manager's own server (down, another address, a token it rejects), which they
                # see in Ajustes: it stays out of the project's reports
                _LOGGER.log(logging.INFO if attempt == 0 else logging.WARNING, "Traccar %s: %s (retrying in %ss)", base, message,
                            RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)], extra={"telemetry": False})
            if stop.is_set():
                break
            await asyncio.sleep(RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)])
            attempt += 1

    async def _deliver(self, devices: Dict[int, str], fixes: List[Fix]) -> None:
        if not fixes:
            return
        from app.services import gps_positions
        async with async_session_factory() as session:
            for fix in sorted(fixes, key=lambda f: f.timestamp):
                vin = devices.get(fix.device_id)
                if vin:
                    try:
                        await gps_positions.handle_fix(session, vin, fix)
                    except Exception as ex:                         # noqa: BLE001 — one bad fix must not kill the feed
                        _LOGGER.warning("Traccar: position of %s discarded: %s", vin[-6:], ex)
                        await session.rollback()
