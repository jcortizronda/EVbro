"""Fuel price history: one snapshot a day of the countries where the server's cars are (owner's request, 07-12-2026).

No country keeps its old prices in its live list, so EVbro writes them down itself, once a day after HISTORY_HOUR (Spain's time):
- `fuel_zone_days`: for every zone (province, department, district) of each country in use, the cheapest and the median price of
  each fuel that day. A few hundred rows a day: every place gets a history of its zone.
- `fuel_station_days`: the price of each station within NEAR_KM of where the cars are (their last positions and the refuels of the
  last 90 days), so «your» station has a line of its own. Kept STATION_DAYS_KEPT days.

Which countries: those whose box (services/fuel_stations.COUNTRIES) holds a car of the server. The lists are the ones the map uses
(downloaded at most once an hour), so a day without anybody looking costs one download per country in use. Running twice on the same
day changes nothing: a country already written today is skipped. `FUEL_PRICE_HISTORY=false` turns it off.
"""
from __future__ import annotations

import datetime
import logging
import statistics
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import FuelStationDay, FuelZoneDay, Refuel, Vehicle
from app.db.session import async_session_factory
from app.services import fuel_stations
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

HISTORY_HOUR = 9                      # Spain's time: the Ministry and France have the morning's prices; Italy, the day before's
TZ = ZoneInfo("Europe/Madrid")
NEAR_KM = 15.0
STATION_DAYS_KEPT = 400
REFUELS_LOOKBACK = datetime.timedelta(days=90)
FUELS = tuple(fuel_stations.FUELS)


def local_day(now: datetime.datetime) -> datetime.date:
    return now.replace(tzinfo=datetime.timezone.utc).astimezone(TZ).date()


async def _places(session: AsyncSession, now: datetime.datetime) -> List[Tuple[float, float]]:
    """Where the server's cars are: their last positions and the refuels of the last 90 days."""
    places = [(lat, lon) for lat, lon in (await session.execute(
        select(Vehicle.latitude, Vehicle.longitude).where(Vehicle.latitude.is_not(None), Vehicle.longitude.is_not(None)))).all()]
    places += [(lat, lon) for lat, lon in (await session.execute(
        select(Refuel.latitude, Refuel.longitude).where(Refuel.latitude.is_not(None), Refuel.longitude.is_not(None),
                                                        Refuel.timestamp >= now - REFUELS_LOOKBACK))).all()]
    # a few hundred refuels around the same towns: one point per ~1 km is enough
    return sorted({(round(lat, 2), round(lon, 2)) for lat, lon in places})


def _countries(places: Iterable[Tuple[float, float]]) -> List[str]:
    found: List[str] = []
    for lat, lon in places:
        for code in fuel_stations.countries_at(lat, lon, NEAR_KM):
            if code not in found:
                found.append(code)
    return found


def zone_figures(stations: Iterable[fuel_stations.Station]) -> Dict[Tuple[str, str], Tuple[float, float, int]]:
    """(zone, fuel) → (cheapest, median, how many stations), over the stations that sell that fuel."""
    prices: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    for s in stations:
        if not s.zone:
            continue
        for fuel, price in s.prices.items():
            if fuel in FUELS:
                prices[(s.zone, fuel)].append(price)
    return {key: (min(v), round(statistics.median(v), 3), len(v)) for key, v in prices.items()}


def near(stations: Iterable[fuel_stations.Station], places: List[Tuple[float, float]], km: float = NEAR_KM) -> List[fuel_stations.Station]:
    """The stations within `km` of any place (a coarse box first: the lists have thousands of stations)."""
    dlat = km / 111.0
    out = []
    for s in stations:
        for lat, lon in places:
            if abs(s.lat - lat) > dlat:
                continue
            if fuel_stations.distance_km(lat, lon, s.lat, s.lon) <= km:
                out.append(s)
                break
    return out


async def _written(session: AsyncSession, country: str, day: datetime.date) -> bool:
    return (await session.execute(select(FuelZoneDay.id).where(FuelZoneDay.country == country, FuelZoneDay.day == day).limit(1))).first() is not None


async def record_day(now: Optional[datetime.datetime] = None) -> Dict[str, int]:
    """Writes today's prices of every country in use that has not been written today. {country: station rows written}."""
    now = now or utcnow()
    day = local_day(now)
    done: Dict[str, int] = {}
    async with async_session_factory() as session:
        places = await _places(session, now)
        for country in _countries(places):
            if await _written(session, country, day):
                continue
            try:
                stations = await fuel_stations.stations(fuel_stations.FRESH, True, country)
            except fuel_stations.Unavailable:
                continue                                    # logged by fuel_stations; tomorrow's turn
            figures = zone_figures(stations)
            if not figures:
                # a list saved before 07-12-2026 has no zones (and the source may be down): nothing is written, the next turn tries
                # again (the first day on production: the Ministry did not answer and the saved list had no provinces)
                _LOGGER.info("Fuel price history of %s not written: its list has no zones yet", country)
                continue
            for (zone, fuel), (low, median, count) in figures.items():
                session.add(FuelZoneDay(country=country, zone=zone[:60], fuel=fuel, day=day, low=low, median=median, stations=count))
            close = near(stations, places)
            # whatever a failed turn of the same day left is replaced, never added to twice (one price per station, fuel and day)
            await session.execute(delete(FuelStationDay).where(FuelStationDay.day == day,
                                                               FuelStationDay.station_id.in_([s.id[:40] for s in close])))
            rows = 0
            for s in close:
                for fuel, price in s.prices.items():
                    session.add(FuelStationDay(station_id=s.id[:40], fuel=fuel, day=day, price=price))
                    rows += 1
            await session.commit()
            done[country] = rows
            _LOGGER.info("Fuel price history of %s written for %s: %d station prices", country, day, rows)
        cut = day - datetime.timedelta(days=STATION_DAYS_KEPT)
        await session.execute(delete(FuelStationDay).where(FuelStationDay.day < cut))
        await session.commit()
    return done


async def maybe_record(now: Optional[datetime.datetime] = None) -> Optional[Dict[str, int]]:
    """The periodic job (services/poller_jobs.py): once a day, from HISTORY_HOUR on."""
    if not settings.FUEL_PRICES_ENABLED or not settings.FUEL_PRICE_HISTORY:
        return None
    now = now or utcnow()
    if now.replace(tzinfo=datetime.timezone.utc).astimezone(TZ).hour < HISTORY_HOUR:
        return None
    return await record_day(now)


async def history(session: AsyncSession, country: str, zone: str, fuel: str, station_id: Optional[str], days: int,
                  today: datetime.date) -> Dict:
    """The last `days` days of a zone (cheapest and median) and, if given, of one station."""
    since = today - datetime.timedelta(days=days)
    zone_rows = (await session.execute(
        select(FuelZoneDay.day, FuelZoneDay.low, FuelZoneDay.median)
        .where(FuelZoneDay.country == country, FuelZoneDay.zone == zone, FuelZoneDay.fuel == fuel, FuelZoneDay.day >= since)
        .order_by(FuelZoneDay.day))).all()
    out = {"zone": {"country": country, "name": zone, "days": [{"day": d.isoformat(), "low": low, "median": median} for d, low, median in zone_rows]},
           "station": None}
    if station_id:
        rows = (await session.execute(
            select(FuelStationDay.day, FuelStationDay.price)
            .where(FuelStationDay.station_id == station_id, FuelStationDay.fuel == fuel, FuelStationDay.day >= since)
            .order_by(FuelStationDay.day))).all()
        out["station"] = {"id": station_id, "days": [{"day": d.isoformat(), "price": p} for d, p in rows]}
    return out


async def recorded_stations(session: AsyncSession, ids: Iterable[str]) -> Set[str]:
    """Which of these stations have a history of their own."""
    wanted = list(ids)
    if not wanted:
        return set()
    rows = (await session.execute(select(FuelStationDay.station_id).where(FuelStationDay.station_id.in_(wanted))
                                  .group_by(FuelStationDay.station_id).having(func.count() > 0))).all()
    return {r[0] for r in rows}
