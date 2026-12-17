"""«Tu año»: the year of a car in a few figures (Estadísticas and, in December and January, a notice on Inicio).

Everything comes from what EVbro already keeps, added up by `services/journeys.py` over the calendar year in the owner's time zone:
km, drives, hours, the share driven on electricity (the car's EV odometer, `services/stats.ev_split`), charges, refuels, the longest
drive and the month with most km. The year starts where the records do: when the first one is after 1 January the answer says so
(`since`), so a car that came to EVbro in November is not shown as a whole year.

Only figures, no places: the summary is made to be shared as a picture, so it carries no address, route or position.
"""
from __future__ import annotations

import datetime
from collections import defaultdict
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChargingSession, Drive, Refuel, Vehicle
from app.services import journeys, zones
from app.services.manual_charges import energy_kwh
from app.services.stats import ev_split


def _r(v: Optional[float], d: int = 1) -> Optional[float]:
    return None if v is None else round(v, d)


def _bounds(year: int, tz) -> tuple[datetime.datetime, datetime.datetime]:
    """1 January 00:00 and 31 December 23:59:59 of `year` in the zone `tz`, as naive UTC (how the tables keep time)."""
    start = datetime.datetime(year, 1, 1, tzinfo=tz).astimezone(datetime.timezone.utc).replace(tzinfo=None)
    end = datetime.datetime(year + 1, 1, 1, tzinfo=tz).astimezone(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(seconds=1)
    return start, end


def _local(dt: datetime.datetime, tz) -> datetime.datetime:
    return dt.replace(tzinfo=datetime.timezone.utc).astimezone(tz)


async def years(session: AsyncSession, vin: str) -> List[int]:
    """The years with a drive, a charge or a refuel, newest first (in the owner's zone)."""
    tz = await zones.of_vin(session, vin)
    firsts = [(await session.execute(select(func.min(col), func.max(col)).where(model.vin == vin))).first()
              for model, col in ((Drive, Drive.start_time), (ChargingSession, ChargingSession.start_time), (Refuel, Refuel.timestamp))]
    instants = [t for pair in firsts if pair for t in pair if t is not None]
    if not instants:
        return []
    first, last = _local(min(instants), tz).year, _local(max(instants), tz).year
    return list(range(last, first - 1, -1))


async def review(session: AsyncSession, vin: str, year: int) -> Dict[str, Any]:
    tz = await zones.of_vin(session, vin)
    start, end = _bounds(year, tz)
    rows = await journeys._rows(session, vin, start, end)
    tank, capacity = await journeys._sheet(session, vin)
    s = journeys._summarize(rows, start, end, tank=tank, capacity=capacity, tz=tz)
    drives = rows["drives"]

    ev_total = ev_known = 0.0
    months: Dict[int, float] = defaultdict(float)
    # what each month's charts draw («Tu año» in cards, 15-12-2026): electric and known km, kWh charged, litres and spending
    per: Dict[int, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    days = set()
    split = ev_split(drives)          # with what the odometers moved while parked after a trip, as Estadísticas does
    for d in drives:
        km = d.distance_km or 0.0
        local = _local(d.start_time, tz)
        months[local.month] += km
        if km >= 1:
            days.add(local.date())
        if id(d) in split:
            ev_known += split[id(d)][0]
            ev_total += split[id(d)][1]
            per[local.month]["known_km"] += split[id(d)][0]
            per[local.month]["ev_km"] += split[id(d)][1]
    for c in rows["charges"]:
        month = _local(c.start_time, tz).month
        per[month]["kwh"] += energy_kwh(c)
        per[month]["cost"] += c.charge_cost or 0.0
    for r in rows["refuels"]:
        month = _local(r.timestamp, tz).month
        per[month]["liters"] += r.liters or 0.0
        per[month]["cost"] += r.total_cost or 0.0
    longest = max(drives, key=lambda d: d.distance_km or 0.0) if drives else None
    top = max(months.items(), key=lambda kv: kv[1]) if months else None
    firsts = [t for t in (drives[0].start_time if drives else None, rows["charges"][0].start_time if rows["charges"] else None,
                          rows["refuels"][0].timestamp if rows["refuels"] else None) if t is not None]
    since = _local(min(firsts), tz).date() if firsts else None
    name = (await session.execute(select(Vehicle.name).where(Vehicle.vin == vin))).scalar_one_or_none()

    return {
        "year": year, "car": name or "Ebro", "years": await years(session, vin),
        "since": since.isoformat() if since and since > datetime.date(year, 1, 1) + datetime.timedelta(days=6) else None,
        "empty": not (drives or rows["charges"] or rows["refuels"]),
        "km": s["drives"]["km"] or 0.0, "drives": s["drives"]["count"], "hours": s["drives"]["hours"] or 0.0, "days": len(days),
        "ev_km": _r(ev_total), "ev_pct": _r(min(100.0, ev_total / ev_known * 100), 0) if ev_known >= 20 else None,
        "kwh_per_100km": s["drives"]["kwh_per_100km"], "kwh_per_100km_approx": s["drives"]["kwh_per_100km_approx"],
        "l_per_100km_hev": s["drives"]["l_per_100km_hev"], "l_per_100km_hev_approx": s["drives"]["l_per_100km_hev_approx"],
        "l_per_100km_combined": s["drives"]["l_per_100km_combined"],
        "l_per_100km_combined_approx": s["drives"]["l_per_100km_combined_approx"],
        "charges": {"count": s["charges"]["count"], "kwh": s["charges"]["kwh"] or 0.0, "cost": s["charges"]["cost"] or 0.0},
        "refuels": {"count": s["refuels"]["count"], "liters": s["refuels"]["liters"] or 0.0, "cost": s["refuels"]["cost"] or 0.0},
        "longest": ({"km": _r(longest.distance_km), "date": _local(longest.start_time, tz).date().isoformat()}
                    if longest is not None and (longest.distance_km or 0) >= 1 else None),
        "top_month": {"month": top[0], "km": _r(top[1])} if top and top[1] >= 1 else None,
        "months": [{"month": m, "km": _r(months.get(m, 0.0)), "ev_km": _r(min(per[m]["ev_km"], per[m]["known_km"])),
                    "known_km": _r(per[m]["known_km"]), "kwh": _r(per[m]["kwh"]), "liters": _r(per[m]["liters"]),
                    "cost": _r(per[m]["cost"], 2)} for m in range(1, 13)],
    }
