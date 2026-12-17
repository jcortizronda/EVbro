"""Addresses from an outside geocoder: OpenStreetMap's Nominatim by default, or any server that speaks its API (`NOMINATIM_URL`).

Everything EVbro sends to that service leaves from this module, under four rules (audit of 27-11-2026, item 36; legal P-6, L-3):

- **Rounded coordinates.** A point is rounded to `NOMINATIM_COORD_DECIMALS` decimals before it is sent, and the house number of
  the answer is not used. 4 by default (a grid of about 11 × 8.5 m, the point moves 8 m at most): the street is the right one
  also in an old town. With 3 (about 111 m, 79 m at most) who receives it cannot tell one building from the next, but in an old
  town the street may be the next one over (measured on 30-11-2026: tests/test_geocoder.py). The owner chose 4 on 30-11-2026: a
  right address matters more to the people who use it. What EVbro stores is never rounded.
- **One request per second for the whole process.** Every request takes the next free second (`_take_turn`); the ones that
  arrive together wait in line, none is thrown away. A call made for somebody looking at the screen may give up when the line is
  long (`max_wait`): the map shows the coordinates, as it does when the service is down.
- **Nothing asked twice.** The answer for a rounded point is kept, «nothing there» included, and two calls for the same point at
  the same time share one request. In memory (a bounded cache, least recently used first out) and, since 30-11-2026, also in the
  database (`geocode_cache`, audit item 48): a restart, that is every deploy, no longer asks again for the same streets. Per
  provider (`NOMINATIM_URL` without its query) and decimals, so another server or another rounding never reuses an answer it did
  not give. An address is asked again after `ADDRESS_TTL_DAYS`, «nothing there» after `NOTHING_TTL_DAYS`; if the service then
  gives no answer (down, an error, the line too long), the old address is used. Nothing of an account is stored with it: only
  the rounded point, the answer and the day. The data retention (services/retention.py) prunes the table.
- **A generic identity.** The User-Agent names the program, its version and where its source is, plus the contact the person
  who runs the server chose to give (`NOMINATIM_CONTACT`). Never anything of an account: no e-mail, no name, no car.

Switched off (`NOMINATIM_ENABLED=false`), out of reach or answering with an error, every function here returns «no address»
and nothing else changes: trips, charges and refuels are stored without one.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import date
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlsplit, urlunsplit

import aiohttp
from sqlalchemy import insert, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app import build_version
from app.config import settings
from app.db.models import GeocodeCache
from app.db.session import async_session_factory, engine
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

# Seconds between two requests, whoever makes them. The public service's limit («an absolute maximum of 1 request per second»);
# a server of one's own does not need it, but no installation makes enough requests for the second to be noticed.
MIN_INTERVAL_S = 1.0
# How long a call made for somebody at the screen (the zone editor) waits for its turn before answering «no address»
INTERACTIVE_MAX_WAIT_S = 5.0
REQUEST_TIMEOUT_S = 6
# From this many decimals on (about 1 m) the point is the exact one and the house number of the answer is kept, as before
EXACT_DECIMALS = 5
DEFAULT_DECIMALS, MIN_DECIMALS, MAX_DECIMALS = 3, 2, 6
PROJECT_URL = "https://github.com/jcortizronda/EVbro"

# How long an answer is good for, in days. Streets are seldom renamed or moved: half a year, so that a renamed street or an
# error fixed in OpenStreetMap shows up within that time, and a point the cars visit often is asked about twice a year. «Nothing
# there» is retried after a month: it is the answer that changes most (a new estate, a road mapped for the first time).
ADDRESS_TTL_DAYS = 180
NOTHING_TTL_DAYS = 30

# The answer of one point is kept under (provider, decimals, rounded lat, rounded lon): another server or another rounding never
# reuses it.
Key = Tuple[str, int, float, float]
# Answers by point, with the day each was asked. Bounded (operations audit A3): the least recently used entry goes first; ~200
# bytes each. "" means the service answered that there is nothing to name there.
GEOCODE_CACHE_MAX = 5000
_GEOCODE_CACHE: "OrderedDict[Any, Tuple[str, date]]" = OrderedDict()
# The request in flight for a point: whoever asks for the same point meanwhile waits for its answer
_INFLIGHT: Dict[Any, "asyncio.Future[Optional[str]]"] = {}
_next_turn: float = 0.0                       # monotonic time from which the next request may leave

_clock = time.monotonic
_sleep = asyncio.sleep


def _today() -> date:
    return utcnow().date()


def reset_state() -> None:
    """Forgets the answers kept in memory and the line of requests, as a restart of the process does (tests; structure audit A2).
    The ones in the database stay, as they do across a restart."""
    global _next_turn
    _GEOCODE_CACHE.clear()
    _INFLIGHT.clear()
    _next_turn = 0.0


def _fresh(value: str, fetched_on: date) -> bool:
    """Whether an answer asked on `fetched_on` is still good: an address for `ADDRESS_TTL_DAYS`, «nothing there» for
    `NOTHING_TTL_DAYS`."""
    return (_today() - fetched_on).days < (ADDRESS_TTL_DAYS if value else NOTHING_TTL_DAYS)


def _cache_get(key: Any) -> Optional[str]:
    """The answer kept in memory for a point while it is still good; None when there is none."""
    entry = _GEOCODE_CACHE.get(key)
    if entry is None:
        return None
    if not _fresh(*entry):
        del _GEOCODE_CACHE[key]
        return None
    _GEOCODE_CACHE.move_to_end(key)
    return entry[0]


def _cache_put(key: Any, value: str, fetched_on: Optional[date] = None) -> None:
    _GEOCODE_CACHE[key] = (value, fetched_on or _today())
    _GEOCODE_CACHE.move_to_end(key)
    while len(_GEOCODE_CACHE) > GEOCODE_CACHE_MAX:
        _GEOCODE_CACHE.popitem(last=False)


def provider() -> str:
    """Who answers, as the stored answers name it: `NOMINATIM_URL` without its query (where a provider's key goes) nor a user
    or password, so no secret reaches the table. Another URL is another provider: its answers are its own."""
    parts = urlsplit(settings.NOMINATIM_URL.strip())
    host = (parts.hostname or "") + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme.lower(), host, parts.path.rstrip("/"), "", ""))[:255]


def _steps(value: float, decimals: int) -> int:
    """A rounded coordinate as the table keeps it: a whole number of steps of 10^-decimals degrees (exact, unlike a float)."""
    return int(round(value * 10 ** decimals))


def _row_key(key: Key) -> Tuple[str, int, int, int]:
    provider_url, decimals, lat, lon = key
    return provider_url, decimals, _steps(lat, decimals), _steps(lon, decimals)


async def _stored(key: Key) -> Optional[Tuple[str, date]]:
    """The answer kept in the database for a point, good or expired: (address or "", day it was asked). None when there is
    none or the database cannot be read (then the service is asked, as before the table existed)."""
    try:
        async with async_session_factory() as session:
            row = await session.get(GeocodeCache, _row_key(key))
    except Exception as e:                          # noqa: BLE001 — a cache: no answer kept, not an error
        _LOGGER.debug("Geocoder: stored answers not readable: %s", type(e).__name__)
        return None
    return (row.address or "", row.fetched_on) if row is not None else None


@asynccontextmanager
async def _without_waiting(conn: AsyncConnection) -> AsyncIterator[None]:
    """SQLite (tests, the demo) has one writer at a time, and whoever asks for an address is usually in the middle of its own
    transaction (a trip or a charge being saved): waiting for it would be waiting for ourselves until the lock times out (5 s).
    There the answer is written only if nobody is writing; it stays in memory anyway. PostgreSQL has no such lock."""
    if conn.dialect.name != "sqlite":
        yield
        return
    before = int((await conn.exec_driver_sql("pragma busy_timeout")).scalar() or 0)
    await conn.exec_driver_sql("pragma busy_timeout = 0")
    try:
        yield
    finally:
        await conn.rollback()                       # nothing if the answer was committed; the failed attempt if it was not
        await conn.exec_driver_sql(f"pragma busy_timeout = {before}")


async def _store(key: Key, value: str) -> None:
    """Keeps an answer in the database, replacing the expired one of the same point. Never fails: if it cannot be written, the
    point is asked again after the next restart, as before the table existed."""
    provider_url, decimals, lat_steps, lon_steps = _row_key(key)
    table = GeocodeCache.__table__
    answer = {"address": value or None, "fetched_on": _today()}
    try:
        async with engine.connect() as conn:
            async with _without_waiting(conn):
                replaced = (await conn.execute(update(table).where(
                    table.c.provider == provider_url, table.c.decimals == decimals,
                    table.c.lat_steps == lat_steps, table.c.lon_steps == lon_steps).values(**answer))).rowcount
                if not replaced:
                    await conn.execute(insert(table).values(provider=provider_url, decimals=decimals, lat_steps=lat_steps,
                                                            lon_steps=lon_steps, **answer))
                await conn.commit()
    except Exception as e:                          # noqa: BLE001 — a cache: kept in memory only, not an error
        _LOGGER.debug("Geocoder: answer not stored: %s", type(e).__name__)


def coord_decimals() -> int:
    """Decimals a coordinate keeps on its way out (`NOMINATIM_COORD_DECIMALS`), within what makes sense: 2 (about 1 km) to 6."""
    try:
        return max(MIN_DECIMALS, min(MAX_DECIMALS, int(settings.NOMINATIM_COORD_DECIMALS)))
    except (TypeError, ValueError):
        return DEFAULT_DECIMALS


def rounded_point(lat: float, lon: float, decimals: Optional[int] = None) -> Tuple[float, float]:
    """The point as it is sent out: each coordinate rounded to `decimals` (the setting when not given)."""
    d = coord_decimals() if decimals is None else decimals
    return round(lat, d) + 0.0, round(lon, d) + 0.0           # + 0.0: «-0.0» becomes «0.0»


def user_agent() -> str:
    """Who the requests say they come from: the program and its version, where its source is and, when the person who runs the
    server gave one, a contact (`NOMINATIM_CONTACT`). `NOMINATIM_USER_AGENT`, when set, is sent as it is instead."""
    custom = _header_text(settings.NOMINATIM_USER_AGENT)
    if custom:
        return custom
    notes = [f"+{_header_text(settings.SOURCE_URL) or PROJECT_URL}"]
    contact = _header_text(settings.NOMINATIM_CONTACT)
    if contact:
        notes.append(contact)
    return f"EVbro/{build_version()} ({'; '.join(notes)})"


def _header_text(value: Any) -> str:
    """A setting as it may travel in a header: printable ASCII on one line, of a sensible length."""
    return "".join(ch for ch in str(value or "") if " " <= ch <= "~").strip()[:200]


def _endpoint(path: str) -> Tuple[str, Dict[str, str]]:
    """The address of one of the service's calls and the parameters `NOMINATIM_URL` itself carries (a provider's key:
    `https://host/v1?key=…` asks `https://host/v1/reverse?key=…&lat=…`)."""
    parts = urlsplit(settings.NOMINATIM_URL.strip())
    url = urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/") + "/" + path, "", ""))
    return url, dict(parse_qsl(parts.query))


async def _take_turn(max_wait: Optional[float]) -> bool:
    """Waits for this request's turn: the next free second after the ones already given out. False, without taking one, when
    the wait would be longer than `max_wait`. Nothing is awaited between reading and writing `_next_turn`, so two tasks never
    get the same second."""
    global _next_turn
    now = _clock()
    turn = max(now, _next_turn)
    wait = turn - now
    if max_wait is not None and wait > max_wait:
        return False
    _next_turn = turn + MIN_INTERVAL_S
    if wait > 0:
        await _sleep(wait)
    return True


async def _get_json(path: str, params: Dict[str, str], max_wait: Optional[float]) -> Tuple[Optional[int], Any]:
    """One request to the service, in its turn: (HTTP status, decoded body). (None, None) when its turn was too far away."""
    if not await _take_turn(max_wait):
        _LOGGER.debug("Geocoder: too many requests waiting; this one is answered without an address")
        return None, None
    url, own = _endpoint(path)
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout) as client:
        async with client.get(url, params={**own, **params}, headers={"User-Agent": user_agent()}) as resp:
            return resp.status, (await resp.json() if resp.status == 200 else None)


def short_address(data: Any, with_number: bool) -> Optional[str]:
    """«Street, town» out of the service's answer (the first piece of its full name when it gives no street), or None when
    it names nothing. The house number only when the exact point was asked for."""
    if not isinstance(data, dict) or not data.get("display_name"):
        return None
    address = data.get("address") or {}
    road = address.get("road") or address.get("pedestrian") or ""
    number = address.get("house_number", "") if with_number else ""
    city = address.get("city") or address.get("town") or address.get("village") or ""
    if road and city:
        return f"{road} {number}, {city}".replace(" ,", ",").strip()
    head = str(data["display_name"]).split(",")[0].strip()
    return f"{head}, {city}" if city else head


async def reverse_geocode(lat: Optional[float], lon: Optional[float], max_wait: Optional[float] = None) -> Optional[str]:
    """The street and town of a point, or None (no position, service off, down or with nothing to say). The point is rounded
    before it leaves and its answer is kept. `max_wait`: seconds this call may wait in line (None: as long as it takes)."""
    if lat is None or lon is None or not settings.NOMINATIM_ENABLED:
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None                           # not a point: nothing to ask (and «nan» would never be found in the cache again)
    decimals = coord_decimals()
    key: Key = (provider(), decimals, *rounded_point(lat, lon, decimals))
    cached = _cache_get(key)
    if cached is not None:
        return cached or None
    pending = _INFLIGHT.get(key)
    if pending is not None and not pending.done() and pending.get_loop() is asyncio.get_running_loop():
        return await asyncio.shield(pending)
    answer: "asyncio.Future[Optional[str]]" = asyncio.get_running_loop().create_future()
    _INFLIGHT[key] = answer
    found: Optional[str] = None
    try:
        found = await _answer(key, max_wait)
    finally:                                  # also when this call is cancelled: whoever waits gets «no address», not the error
        if _INFLIGHT.get(key) is answer:
            del _INFLIGHT[key]
        if not answer.done():
            answer.set_result(found)
    return found


async def _answer(key: Key, max_wait: Optional[float]) -> Optional[str]:
    """The answer of a point not in memory: the one in the database while it is good, otherwise the service's. When the service
    gives none (down, an error, the line too long), an expired one is better than nothing."""
    stored = await _stored(key)
    if stored is not None and _fresh(*stored):
        _cache_put(key, *stored)
        return stored[0] or None
    asked, found = await _ask_reverse(key, max_wait)
    if not asked and stored is not None:
        return stored[0] or None
    return found


async def _ask_reverse(key: Key, max_wait: Optional[float]) -> Tuple[bool, Optional[str]]:
    """(whether the service answered, the address it gave). An answer, «nothing there» included, is kept in memory and in the
    database; a failure is not kept: the point is asked again next time."""
    _, decimals, lat, lon = key
    exact = decimals >= EXACT_DECIMALS
    params = {
        "lat": f"{lat:.{decimals}f}",
        "lon": f"{lon:.{decimals}f}",
        "format": "jsonv2",
        # the nearest building or place, whose street is the one used: asking for «the street» (17) names footpaths and
        # neighbourhoods instead (measured on 30-11-2026, 5 of 12 points)
        "zoom": "18",
        "addressdetails": "1",
    }
    try:
        status, data = await _get_json("reverse", params, max_wait)
    except Exception as e:                          # noqa: BLE001 — an outside service: no address, not an error
        _LOGGER.debug("Reverse geocoding failed: %s", type(e).__name__)
        return False, None
    if status != 200:
        return False, None
    found = short_address(data, with_number=exact)
    _cache_put(key, found or "")
    await _store(key, found or "")
    return True, found


async def search_addresses(query: str, max_wait: Optional[float] = None) -> List[Dict[str, Any]]:
    """Places that match some words (the search box of the zone editor): name and coordinates of each, [] when the service
    is off, down or finds nothing. The words are what the person typed, sent as they are; nothing is kept."""
    q = (query or "").strip()
    if len(q) < 2 or not settings.NOMINATIM_ENABLED:
        return []
    params = {"q": q, "format": "jsonv2", "limit": "5", "addressdetails": "1"}
    try:
        status, items = await _get_json("search", params, max_wait)
    except Exception as ex:                       # noqa: BLE001 — an outside search service: no results, not an error page
        _LOGGER.debug("Address search failed: %s", type(ex).__name__)
        return []
    if status != 200 or not isinstance(items, list):
        return []
    found = []
    for it in items:
        try:
            if isinstance(it, dict) and it.get("lat") and it.get("lon"):
                found.append({"name": it.get("display_name"), "lat": float(it["lat"]), "lon": float(it["lon"])})
        except (TypeError, ValueError):
            continue                              # a place without usable coordinates is left out, the rest stay
    return found
