"""«Tu mes»: a month of a car in a few cards with charts (Estadísticas, a notice on Inicio in the first days of the next month and a
phone notice on the 1st).

Built like «Tu año» (services/year_review.py), over a calendar month in the owner's time zone, and with what the charts need: km of
each day (split into electric and petrol by the car's EV odometer, `services/stats.ev_split`), km of each week, the hour each charge
started, the previous month's figures to compare with, and an estimate of what the electric km saved against doing them on petrol.

The saving uses the same pieces as «¿Gasolina o enchufe?» (services/plug_or_petrol.py), taken as they were at the end of the month:
the car's petrol consumption in hybrid mode and its electric consumption over the 90 days before, the petrol price it paid (or the
stations around it) and what its grid kWh cost where it charges. saving = electric km ÷ 100 × (petrol € per 100 km − grid kWh per
100 km × € per grid kWh). Without one of them, or when it does not come out positive, there is no saving to show.

Only figures, no places: the summary is made to be shared as a picture.
"""
from __future__ import annotations

import calendar
import datetime
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChargingSession, Drive, Refuel, Vehicle
from app.services import journeys, plug_or_petrol, zones
from app.services.stats import ev_split
from app.timeutil import utcnow

MIN_EV_KNOWN_KM = 20.0          # below this many km with the EV odometer known, a share of electric km says nothing
MIN_SAVING_EUR = 1.0


def _r(v: Optional[float], d: int = 1) -> Optional[float]:
    return None if v is None else round(v, d)


def _bounds(year: int, month: int, tz) -> Tuple[datetime.datetime, datetime.datetime]:
    """The first and the last instant of the month in the zone `tz`, as naive UTC (how the tables keep time)."""
    nxt = (year + 1, 1) if month == 12 else (year, month + 1)
    start = datetime.datetime(year, month, 1, tzinfo=tz).astimezone(datetime.timezone.utc).replace(tzinfo=None)
    end = (datetime.datetime(*nxt, 1, tzinfo=tz).astimezone(datetime.timezone.utc).replace(tzinfo=None)
           - datetime.timedelta(seconds=1))
    return start, end


def previous(year: int, month: int) -> Tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _local(dt: datetime.datetime, tz) -> datetime.datetime:
    return dt.replace(tzinfo=datetime.timezone.utc).astimezone(tz)


async def _span(session: AsyncSession, vin: str) -> Optional[Tuple[datetime.datetime, datetime.datetime]]:
    """The first and the newest record of the car (a drive, a charge or a refuel), naive UTC; None without any."""
    pairs = [(await session.execute(select(func.min(col), func.max(col)).where(model.vin == vin))).first()
             for model, col in ((Drive, Drive.start_time), (ChargingSession, ChargingSession.start_time), (Refuel, Refuel.timestamp))]
    instants = [t for pair in pairs if pair for t in pair if t is not None]
    return (min(instants), max(instants)) if instants else None


async def months(session: AsyncSession, vin: str, tz=None) -> List[Dict[str, int]]:
    """The months from the first record of the car to the newest one, newest first (in the owner's zone)."""
    tz = tz or await zones.of_vin(session, vin)
    span = await _span(session, vin)
    if span is None:
        return []
    first, last = _local(span[0], tz), _local(span[1], tz)
    out, y, m = [], last.year, last.month
    while (y, m) >= (first.year, first.month):
        out.append({"year": y, "month": m})
        y, m = previous(y, m)
    return out


def _ev_share(drives: list) -> Tuple[float, float, Dict[int, Tuple[float, float]]]:
    """(electric km, km with the EV odometer known, the split of each trip) of a list of trips."""
    split = ev_split(drives)
    ev_total = sum(v[1] for v in split.values())
    known = sum(v[0] for v in split.values())
    return ev_total, known, split


def _pct(ev_total: float, known: float) -> Optional[float]:
    return _r(min(100.0, ev_total / known * 100), 0) if known >= MIN_EV_KNOWN_KM else None


async def _saving(session: AsyncSession, vin: str, ev_km: float, at: datetime.datetime) -> Optional[Dict[str, Any]]:
    """What the month's electric km saved against petrol, with the figures of the 90 days before `at`; None without one of them."""
    if ev_km < 1:
        return None
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        return None
    cmp = await plug_or_petrol.compare(session, vehicle, now=at)
    places = await plug_or_petrol._places(session, vehicle, at)
    kwh = sum(p["kwh"] for p in places)
    if cmp["petrol_100km"] is None or not cmp["grid_kwh_100km"] or kwh <= 0:
        return None
    price = sum(p["kwh"] * p["price"] for p in places) / kwh
    electricity_100km = cmp["grid_kwh_100km"] * price
    saved = ev_km / 100.0 * (cmp["petrol_100km"] - electricity_100km)
    if saved < MIN_SAVING_EUR:
        return None
    return {"eur": round(saved), "petrol_100km": cmp["petrol_100km"], "electricity_100km": round(electricity_100km, 2),
            "petrol_price": cmp["petrol_price"], "kwh_price": round(price, 3)}


async def review(session: AsyncSession, vin: str, year: int, month: int) -> Dict[str, Any]:
    tz = await zones.of_vin(session, vin)
    start, end = _bounds(year, month, tz)
    rows = await journeys._rows(session, vin, start, end)
    tank, capacity = await journeys._sheet(session, vin)
    s = journeys._summarize(rows, start, end, tank=tank, capacity=capacity, tz=tz)
    drives, charges, refuels = rows["drives"], rows["charges"], rows["refuels"]
    length = calendar.monthrange(year, month)[1]

    ev_total, ev_known, split = _ev_share(drives)
    days: Dict[int, List[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])        # km, electric km, km whose split is known
    for d in drives:
        km = d.distance_km or 0.0
        day = days[_local(d.start_time, tz).day]
        day[0] += km
        if id(d) in split:
            trip_km, trip_ev = split[id(d)]
            day[1] += min(trip_ev, trip_km)
            day[2] += trip_km
    per_day = [{"day": n, "km": _r(days[n][0]) if n in days else 0.0, "ev_km": _r(days[n][1]) if n in days else 0.0,
                "known_km": _r(days[n][2]) if n in days else 0.0} for n in range(1, length + 1)]
    weeks = []
    for first in range(1, length + 1, 7):
        last = min(first + 6, length)
        weeks.append({"from": first, "to": last, "km": _r(sum(days[n][0] for n in range(first, last + 1) if n in days))})
    hours = [0] * 24
    for c in charges:
        hours[_local(c.start_time, tz).hour] += 1

    py, pm = previous(year, month)
    p_start, p_end = _bounds(py, pm, tz)
    p_rows = await journeys._rows(session, vin, p_start, p_end)
    p = journeys._summarize(p_rows, p_start, p_end, tank=tank, capacity=capacity, tz=tz)
    p_ev, p_known, _ = _ev_share(p_rows["drives"])
    prev_empty = not (p_rows["drives"] or p_rows["charges"] or p_rows["refuels"])

    longest = max(drives, key=lambda d: d.distance_km or 0.0) if drives else None
    top_day = max(per_day, key=lambda x: x["km"]) if drives else None
    span = await _span(session, vin)
    since = _local(span[0], tz).date() if span and start <= span[0] <= end else None
    name = (await session.execute(select(Vehicle.name).where(Vehicle.vin == vin))).scalar_one_or_none()
    km = s["drives"]["km"] or 0.0
    energy_cost = (s["charges"]["cost"] or 0.0) + (s["refuels"]["cost"] or 0.0)
    at = min(end, utcnow())

    return {
        "year": year, "month": month, "days_in_month": length, "car": name or "Ebro", "months": await months(session, vin, tz),
        # the month starts where the records of the car do: «Desde el 12» when EVbro started counting in the middle of it
        "since": since.isoformat() if since and since.day > 3 else None,
        "empty": not (drives or charges or refuels),
        "km": km, "drives": s["drives"]["count"], "hours": s["drives"]["hours"] or 0.0,
        "days_driven": sum(1 for x in per_day if x["km"] >= 1),
        "ev_km": _r(ev_total), "ev_pct": _pct(ev_total, ev_known),
        "kwh_per_100km": s["drives"]["kwh_per_100km"], "kwh_per_100km_approx": s["drives"]["kwh_per_100km_approx"],
        "l_per_100km_hev": s["drives"]["l_per_100km_hev"], "l_per_100km_hev_approx": s["drives"]["l_per_100km_hev_approx"],
        "charges": {"count": s["charges"]["count"], "kwh": s["charges"]["kwh"] or 0.0, "cost": s["charges"]["cost"] or 0.0,
                    "hours": hours},
        "refuels": {"count": s["refuels"]["count"], "liters": s["refuels"]["liters"] or 0.0, "cost": s["refuels"]["cost"] or 0.0},
        "energy_cost": round(energy_cost, 2), "cost_per_100km": round(energy_cost / km * 100, 2) if km >= 1 else None,
        "saving": await _saving(session, vin, ev_total, at),
        "per_day": per_day, "weeks": weeks,
        "longest": ({"km": _r(longest.distance_km), "date": _local(longest.start_time, tz).date().isoformat()}
                    if longest is not None and (longest.distance_km or 0) >= 1 else None),
        "top_day": {"day": top_day["day"], "km": top_day["km"]} if top_day and top_day["km"] >= 1 else None,
        "previous": None if prev_empty else {
            "year": py, "month": pm, "km": p["drives"]["km"] or 0.0, "ev_pct": _pct(p_ev, p_known),
            "kwh_per_100km": p["drives"]["kwh_per_100km"], "l_per_100km_hev": p["drives"]["l_per_100km_hev"]},
    }

