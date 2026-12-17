"""Fuel stations and their prices (Repostajes → «Gasolineras cercanas», and the price of a detected refuel).

Spain's source is the Ministry's open service (Geoportal de Gasolineras, MITECO): one JSON with every station in Spain (≈11 500),
its position, brand, address, opening hours and the price of each fuel, refreshed by the Ministry several times a day. No key.
Since 07-12-2026 also France, Italy and Portugal (services/fuel_sources.py), each one its own whole-country list.

A country's list is downloaded at most once an hour and only when someone needs it there (a look at the map, a refuel to price):
never on a timer. Which countries a point needs comes from rough boxes around each one (`COUNTRIES`), grown by the search radius:
near a border both lists are read and the stations of both are shown. What was parsed is kept in memory and in DATA_DIR (Spain's in
`fuel_stations.json`, the others in `fuel_stations_<country>.json`), so a restart does not download it again. When a download fails
the last list stays in use. `FUEL_PRICE_COUNTRIES` chooses the countries offered (all four by default).
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import math
import os
from dataclasses import asdict, dataclass, field
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

import aiohttp

from app.config import get_data_dir, settings
from app.services import fuel_discounts, fuel_sources
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

# The Ministry's list. Its old host (sedeaplicaciones.minetur.gob.es) answers 503 to everybody since 02-12-2026; the same service,
# with the same paths and the same JSON, answers on energia.serviciosmin.gob.es (seen 11-12-2026). The old one is kept behind it in
# case it comes back while the new one fails.
SOURCE_URLS = (
    "https://energia.serviciosmin.gob.es/ServiciosRestCarburantes/PreciosCarburantes/EstacionesTerrestres/",
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/PreciosCarburantes/EstacionesTerrestres/",
)
FRESH = datetime.timedelta(hours=1)            # the map: not older than this (the Ministry refreshes it several times a day)
USABLE = datetime.timedelta(hours=12)          # a detected refuel: a price from this morning is still the day's price
STALE_LIST = datetime.timedelta(hours=24)      # the page warns that the prices are old (the source has not answered for a day)
DOWNLOAD_TIMEOUT = 60                          # seconds (12 MB)
CACHE_FILE = "fuel_stations.json"

# the petrol fuels a petrol hybrid takes: key → the Ministry's field; the first is the default (95 E5)
FUELS: Dict[str, str] = {
    "g95e5": "Precio Gasolina 95 E5",
    "g95e10": "Precio Gasolina 95 E10",
    "g95e5p": "Precio Gasolina 95 E5 Premium",
    "g98e5": "Precio Gasolina 98 E5",
    "g98e10": "Precio Gasolina 98 E10",
}
DEFAULT_FUEL = "g95e5"
# a refuel is priced with the station's 95 E5 or, when it does not sell it, its 95 E10
REFUEL_FUELS = ("g95e5", "g95e10")
# how far the car may be from the station's registered point to take it for the station where it refuelled (the point is often
# the entrance and the pumps are some metres in)
REFUEL_MATCH_M = 250


@dataclass
class Station:
    id: str
    name: str
    address: str
    town: str
    hours: str
    lat: float
    lon: float
    prices: Dict[str, float] = field(default_factory=dict)
    country: str = "es"
    zone: str = ""          # province (Spain, Italy), department (France) or district (Portugal): the price history's zone


def _new_state() -> Dict:
    return {"stations": None, "fetched_at": None, "source_time": None, "loaded": False}


_states: Dict[str, Dict] = {}
_locks: Dict[str, asyncio.Lock] = {}
_behind: Optional[asyncio.Task] = None          # the last download behind an old list (stations(wait=False)); one per country runs
_behinds: Dict[str, asyncio.Task] = {}


def _st(country: str) -> Dict:
    return _states.setdefault(country, _new_state())


def _lock(country: str) -> asyncio.Lock:
    return _locks.setdefault(country, asyncio.Lock())


def _number(text) -> Optional[float]:
    """«1,519» → 1.519; empty → None (the Ministry writes Spanish decimals as text)."""
    if text is None:
        return None
    s = str(text).strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _tidy(text) -> str:
    return " ".join(str(text or "").split())


def parse(payload: Dict) -> List[Station]:
    """The Ministry's JSON → stations with a position and at least one petrol price (the rest are left out)."""
    out: List[Station] = []
    for row in payload.get("ListaEESSPrecio") or []:
        lat, lon = _number(row.get("Latitud")), _number(row.get("Longitud (WGS84)"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        prices = {key: p for key, source in FUELS.items() if (p := _number(row.get(source))) is not None and 0.3 < p < 5}
        if not prices:
            continue
        out.append(Station(id=str(row.get("IDEESS") or ""), name=_tidy(row.get("Rótulo")) or "Gasolinera", address=_tidy(row.get("Dirección")),
                           town=_tidy(row.get("Localidad") or row.get("Municipio")), hours=_tidy(row.get("Horario")), lat=lat, lon=lon,
                           prices=prices, zone=_tidy(row.get("Provincia")).title()))
    return out


def _cache_path(country: str = "es") -> str:
    return os.path.join(get_data_dir(), CACHE_FILE if country == "es" else f"fuel_stations_{country}.json")


def _load_cache(country: str = "es") -> None:
    """The list saved by an earlier run (once per process and country)."""
    state = _st(country)
    state["loaded"] = True
    try:
        with open(_cache_path(country), encoding="utf-8") as f:
            saved = json.load(f)
        state["stations"] = [Station(**s) for s in saved["stations"]]
        state["fetched_at"] = datetime.datetime.fromisoformat(saved["fetched_at"])
        state["source_time"] = saved.get("source_time")
    except FileNotFoundError:
        pass
    except Exception as e:                                   # noqa: BLE001 — a broken cache is simply downloaded again
        _LOGGER.warning("The saved fuel station list of %s could not be read: %s", country, e)


def _save_cache(country: str = "es") -> None:
    state = _st(country)
    try:
        path = _cache_path(country)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"fetched_at": state["fetched_at"].isoformat(), "source_time": state["source_time"],
                       "stations": [asdict(s) for s in state["stations"]]}, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
    except Exception as e:                                   # noqa: BLE001 — without the file it is only downloaded again after a restart
        _LOGGER.warning("The fuel station list of %s could not be saved: %s", country, e)


async def _download() -> Dict:
    """The Ministry's list from the first of `SOURCE_URLS` that gives it; the error of the last one when none does."""
    timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT)
    error: Exception = RuntimeError("no source")
    async with aiohttp.ClientSession(timeout=timeout, headers={"Accept": "application/json", "User-Agent": "EVbro"}) as client:
        for url in SOURCE_URLS:
            try:
                async with client.get(url) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    text = await resp.text(encoding="utf-8")
                payload = json.loads(text.lstrip("\ufeff"))
                if str(payload.get("ResultadoConsulta", "")).upper() != "OK":
                    raise RuntimeError(f"ResultadoConsulta={payload.get('ResultadoConsulta')!r}")
                return payload
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, RuntimeError) as e:
                error = e
    raise error


class Unavailable(Exception):
    """No list of stations: never downloaded and the source cannot be reached (or the feature is off)."""


async def _fetch_spain() -> Tuple[List[Station], Optional[str]]:
    payload = await _download()                              # looked up at call time: the tests replace it
    return parse(payload), _tidy(payload.get("Fecha")) or None


def _from_dicts(fetch: Callable[[], Awaitable[Tuple[List[Dict], Optional[str]]]]) -> Callable[[], Awaitable[Tuple[List[Station], Optional[str]]]]:
    async def run() -> Tuple[List[Station], Optional[str]]:
        rows, source_time = await fetch()
        return [Station(**r) for r in rows], source_time
    return run


@dataclass(frozen=True)
class Country:
    code: str
    source: str                                   # who publishes the prices, as the list names it (attribution)
    boxes: Tuple[Tuple[float, float, float, float], ...]      # (south, west, north, east): where its stations are, roughly
    fetch: Callable[[], Awaitable[Tuple[List[Station], Optional[str]]]]


# Rough boxes, on purpose a little wide: a point inside two of them reads both lists (a border town sees both sides). France's
# starts at 42.3° N so Barcelona and Girona do not download it; Portugal's covers the mainland only (the DGEG list does not reach
# Madeira or the Azores).
COUNTRIES: Dict[str, Country] = {
    "es": Country("es", "Ministerio para la Transición Ecológica",
                  ((35.9, -9.5, 43.9, 4.5), (27.5, -18.3, 29.5, -13.3), (35.1, -5.5, 36.0, -2.8)), lambda: _fetch_spain()),
    "fr": Country("fr", "prix-carburants.gouv.fr", ((42.3, -5.2, 51.2, 8.3), (41.3, 8.5, 43.1, 9.6)), _from_dicts(fuel_sources.fetch_france)),
    "it": Country("it", "Ministero delle Imprese e del Made in Italy (MIMIT)", ((35.4, 6.6, 47.1, 18.6),), _from_dicts(fuel_sources.fetch_italy)),
    "pt": Country("pt", "Direção-Geral de Energia e Geologia (DGEG)", ((36.9, -9.6, 42.2, -6.1),), _from_dicts(fuel_sources.fetch_portugal)),
}


def enabled_countries() -> List[str]:
    wanted = [c.strip().lower() for c in str(settings.FUEL_PRICE_COUNTRIES or "").split(",")]
    return [c for c in wanted if c in COUNTRIES]


def countries_at(lat: float, lon: float, radius_km: float = 0.0) -> List[str]:
    """The countries whose box the circle touches, among the enabled ones (Spain first)."""
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(lat))))
    found = []
    for code in enabled_countries():
        for south, west, north, east in COUNTRIES[code].boxes:
            if south - dlat <= lat <= north + dlat and west - dlon <= lon <= east + dlon:
                found.append(code)
                break
    return found


def _fresh(max_age: datetime.timedelta, country: str = "es") -> bool:
    state = _st(country)
    fetched = state["fetched_at"]
    return state["stations"] is not None and fetched is not None and utcnow() - fetched < max_age


async def stations(max_age: datetime.timedelta = FRESH, wait: bool = True, country: str = "es") -> List[Station]:
    """Every station of a country, downloading its list again when it is older than `max_age`. A failed download keeps the last list.

    `wait=False` (the map): an old list is answered at once and the new one is downloaded behind it, for the next request (the
    person who opened the map first after the hour turned waited for the whole download); only when there is no list at all is the
    download waited for."""
    if not settings.FUEL_PRICES_ENABLED or country not in enabled_countries():
        raise Unavailable("off")
    state = _st(country)
    if not state["loaded"]:
        _load_cache(country)
    if _fresh(max_age, country):
        return state["stations"]
    if not wait and state["stations"] is not None:
        _refresh_behind(max_age, country)
        return state["stations"]
    return await _refresh(max_age, country)


async def stations_around(lat: float, lon: float, radius_km: float, max_age: datetime.timedelta = FRESH,
                          wait: bool = True) -> Tuple[List[Station], List[str]]:
    """The stations of every country the circle touches, and the countries whose list could be had. Unavailable when the circle
    is in some country and none of their lists can be had; ([], []) when it is in none."""
    wanted = countries_at(lat, lon, radius_km)
    found: List[Station] = []
    had: List[str] = []
    for code in wanted:
        try:
            found.extend(await stations(max_age, wait, code))
            had.append(code)
        except Unavailable:
            continue
    if wanted and not had:
        raise Unavailable("no list for " + ",".join(wanted))
    return found, had


def _refresh_behind(max_age: datetime.timedelta, country: str = "es") -> None:
    global _behind
    task = _behinds.get(country)
    if task is None or task.done():
        _behinds[country] = _behind = asyncio.create_task(_refresh_quietly(max_age, country))


async def _refresh_quietly(max_age: datetime.timedelta, country: str = "es") -> None:
    try:
        await _refresh(max_age, country)
    except Unavailable:
        pass                                                 # already logged; the old list stays


async def _refresh(max_age: datetime.timedelta, country: str = "es") -> List[Station]:
    state = _st(country)
    async with _lock(country):
        if _fresh(max_age, country):                         # another request downloaded it while this one waited for the lock
            return state["stations"]
        try:
            parsed, source_time = await COUNTRIES[country].fetch()
            if not parsed:
                raise RuntimeError("empty list")
            state.update(stations=parsed, fetched_at=utcnow(), source_time=source_time)
            _save_cache(country)
            _LOGGER.info("Fuel station list of %s downloaded: %d stations (%s)", country, len(parsed), source_time)
        except Exception as e:                               # noqa: BLE001 — the source failing must not break the map or the poller
            _LOGGER.warning("The fuel station list of %s could not be downloaded: %s", country, e, extra={"telemetry": False})
            if state["stations"] is None:
                raise Unavailable(str(e)) from e
        return state["stations"]


def info(country: str = "es") -> Dict:
    """When a country's list in use was downloaded, the time its source gives for it, and who the source is."""
    state = _st(country)
    fetched = state["fetched_at"]
    # `stale`: the list in use could not be renewed for a day (its source down): the page says so above the list
    return {"country": country, "source": COUNTRIES[country].source,
            "fetched_at": fetched.isoformat() + "Z" if fetched else None, "source_time": state["source_time"],
            "stale": bool(fetched and utcnow() - fetched > STALE_LIST)}


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def nearby(all_stations: List[Station], lat: float, lon: float, radius_km: float, fuel, limit: int) -> List[Dict]:
    """The stations within `radius_km` that sell `fuel` (one key, or several: the first of them in FUELS order that each station
    sells, so 95 E5 and 95 E10 show every station of Spain and of France), nearest first, each with its distance, the fuel used
    (`fuel`) and its price."""
    wanted = [f for f in FUELS if f in ([fuel] if isinstance(fuel, str) else list(fuel))]
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(lat))))
    found = []
    for s in all_stations:
        if abs(s.lat - lat) > dlat or abs(s.lon - lon) > dlon:
            continue
        used = next((f for f in wanted if f in s.prices), None)
        if used is None:
            continue
        d = distance_km(lat, lon, s.lat, s.lon)
        if d <= radius_km:
            found.append((d, s, used))
    found.sort(key=lambda x: x[0])
    # a station without a name (France publishes none) is named by its address
    return [{"id": s.id, "name": s.name or s.address or s.town, "address": s.address, "town": s.town, "hours": s.hours, "lat": s.lat,
             "lon": s.lon, "country": s.country, "distance_km": round(d, 2), "fuel": used, "price": s.prices[used]}
            for d, s, used in found[:limit]]


def at_station(all_stations: List[Station], lat: float, lon: float, within_m: float = REFUEL_MATCH_M) -> Optional[Station]:
    """The station the car is at: the nearest one within `within_m` metres, or None."""
    best, best_d = None, within_m / 1000.0
    for s in all_stations:
        if abs(s.lat - lat) > 0.01 or abs(s.lon - lon) > 0.015:
            continue
        d = distance_km(lat, lon, s.lat, s.lon)
        if d <= best_d:
            best, best_d = s, d
    return best


async def price_refuel(refuel, discounts=()) -> bool:
    """A detected refuel takes the price per litre (95 E5, or E10) and the name of the station where the car was, and its cost
    (estimated litres × price). `discounts`: the space's (services/fuel_discounts.py); the price is the one the best of them leaves
    at that station. Nothing changes when the car was not at a known station or the list cannot be had."""
    if refuel.latitude is None or refuel.longitude is None or refuel.price_per_liter is not None:
        return False
    try:
        all_stations, _had = await asyncio.wait_for(stations_around(refuel.latitude, refuel.longitude, 1.0, USABLE),
                                                    timeout=2 * DOWNLOAD_TIMEOUT + 10)
    except (Unavailable, asyncio.TimeoutError):
        return False
    station = at_station(all_stations, refuel.latitude, refuel.longitude)
    if station is None:
        return False
    # a list that could not be renewed is still the map's, but not the day's price: from 02 to 07-12-2026 the Ministry did not answer
    # and refuels were priced with the list of 02-12
    if not _fresh(USABLE, station.country):
        return False
    price = next((station.prices[f] for f in REFUEL_FUELS if f in station.prices), None)
    if price is None:
        return False
    price, _used = fuel_discounts.best(price, station.name, discounts)
    refuel.price_per_liter = price
    refuel.station = refuel.station or (station.name or station.address)[:150]
    if refuel.liters:
        refuel.total_cost = round(refuel.liters * price, 2)
    return True


def _reset_for_tests() -> None:
    global _behind
    _states.clear()
    _locks.clear()
    _behinds.clear()
    _behind = None
