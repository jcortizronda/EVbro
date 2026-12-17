"""«¿Gasolina o enchufe?»: what 100 km cost on electricity and on petrol for this car, and the electricity price below which plugging
in pays (owner's request, 07-12-2026; analysis in the project notes of that day).

Everything comes from what EVbro already has of the car, never from catalogue figures:
- the electric consumption (kWh/100 km of the fully electric trips) and the petrol one in hybrid mode (l/100 km «HEV»), both of the
  last DAYS days, with the rules and the «≈» of services/fuel_consumption.py;
- the charging losses of the car sheet (the grid's kWh behind the battery's, services/energy_recalc.grid_kwh);
- what its charges cost per grid kWh in each place (the tariff of a geofence or the price typed on a charge; a charge outside every
  geofence with no price typed is 0 € by default and says nothing about a price, so it is left out);
- the petrol price: the median of the refuels of the last PETROL_DAYS days with a price, or else the median of 95 at the stations
  within 10 km of the car (only from a list of the day: services/fuel_stations.USABLE).

The break-even price: petrol € per 100 km ÷ grid kWh per 100 km. A charge cheaper than that per kWh makes the electric km cheaper than
the petrol one. It is an estimate: the consumptions move with the season and the driving, and it says so.
"""
from __future__ import annotations

import datetime
import statistics
from collections import defaultdict
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChargingSession, Drive, Geofence, Refuel, Vehicle
from app.services import fuel_consumption, fuel_stations
from app.services.energy_recalc import grid_kwh
from app.timeutil import utcnow

DAYS = 90
PETROL_DAYS = 60
STATION_KM = 10.0
MIN_PLACE_KWH = 5.0            # a place with less charged than this in the period is too few charges to give its price


def _median(values: List[float]) -> Optional[float]:
    return round(statistics.median(values), 3) if values else None


async def _petrol_price(session: AsyncSession, vehicle: Vehicle, now: datetime.datetime) -> Dict[str, Any]:
    prices = [p for (p,) in (await session.execute(
        select(Refuel.price_per_liter).where(Refuel.vin == vehicle.vin, Refuel.price_per_liter.is_not(None),
                                             Refuel.timestamp >= now - datetime.timedelta(days=PETROL_DAYS)))).all() if p and 0.3 < p < 5]
    if prices:
        return {"price": _median(prices), "from": "refuels", "count": len(prices)}
    if vehicle.latitude is None or vehicle.longitude is None:
        return {"price": None, "from": None, "count": 0}
    try:
        around, had = await fuel_stations.stations_around(vehicle.latitude, vehicle.longitude, STATION_KM, wait=False)
    except fuel_stations.Unavailable:
        return {"price": None, "from": None, "count": 0}
    fresh = [c for c in had if fuel_stations._fresh(fuel_stations.USABLE, c)]
    near = fuel_stations.nearby([s for s in around if s.country in fresh], vehicle.latitude, vehicle.longitude, STATION_KM,
                                ["g95e5", "g95e10"], 500)
    return {"price": _median([s["price"] for s in near]), "from": "stations" if near else None, "count": len(near)}


async def _places(session: AsyncSession, vehicle: Vehicle, now: datetime.datetime) -> List[Dict[str, Any]]:
    """Each place's price per grid kWh over the period (most charged first), from the charges with a real price."""
    charges = (await session.execute(select(ChargingSession).where(
        ChargingSession.vin == vehicle.vin, ChargingSession.end_time.is_not(None),
        ChargingSession.start_time >= now - datetime.timedelta(days=DAYS)))).scalars().all()
    names: Dict[int, str] = {}
    ids = {c.geofence_id for c in charges if c.geofence_id}
    if ids:
        names = {g.id: g.name for g in (await session.execute(select(Geofence).where(Geofence.id.in_(ids)))).scalars()}
    sums: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0.0])
    for c in charges:
        if c.charge_cost is None or (c.cost_mode == "default" and not c.cost_typed):
            continue                                        # 0 € outside every geofence: not a price
        energy = c.kwh_used or grid_kwh(c.kwh_added or 0.0, vehicle.charge_loss_pct)
        if energy <= 0:
            continue
        place = names.get(c.geofence_id) or (c.address or "")
        sums[place][0] += energy
        sums[place][1] += c.charge_cost
    out = [{"name": name, "kwh": round(kwh, 1), "price": round(cost / kwh, 3)} for name, (kwh, cost) in sums.items() if kwh >= MIN_PLACE_KWH]
    return sorted(out, key=lambda p: -p["kwh"])


async def compare(session: AsyncSession, vehicle: Vehicle, now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    now = now or utcnow()
    drives = (await session.execute(select(Drive).where(
        Drive.vin == vehicle.vin, Drive.end_time.is_not(None), Drive.start_time >= now - datetime.timedelta(days=DAYS)))).scalars().all()
    ev = fuel_consumption.ev_figure(drives, vehicle.battery_capacity_kwh)
    hev = fuel_consumption.petrol_figures(drives, vehicle.fuel_tank_liters)
    petrol = await _petrol_price(session, vehicle, now)
    places = await _places(session, vehicle, now)
    missing = [name for name, value in (("ev", ev["kwh_per_100km"]), ("hev", hev["l_per_100km_hev"]), ("petrol_price", petrol["price"]))
               if value is None]
    out: Dict[str, Any] = {
        "days": DAYS, "missing": missing,
        "ev_kwh_100km": ev["kwh_per_100km"], "ev_approx": ev["kwh_per_100km_approx"],
        "hev_l_100km": hev["l_per_100km_hev"], "hev_approx": hev["l_per_100km_hev_approx"],
        "loss_pct": vehicle.charge_loss_pct or 0.0, "petrol_price": petrol["price"], "petrol_from": petrol["from"],
        "petrol_100km": None, "grid_kwh_100km": None, "break_even": None, "places": [],
    }
    if ev["kwh_per_100km"] is not None:
        out["grid_kwh_100km"] = grid_kwh(ev["kwh_per_100km"], vehicle.charge_loss_pct)
    if hev["l_per_100km_hev"] is not None and petrol["price"] is not None:
        out["petrol_100km"] = round(hev["l_per_100km_hev"] * petrol["price"], 2)
    if out["petrol_100km"] is not None and out["grid_kwh_100km"]:
        out["break_even"] = round(out["petrol_100km"] / out["grid_kwh_100km"], 3)
    if out["grid_kwh_100km"]:
        out["places"] = [dict(p, ev_100km=round(out["grid_kwh_100km"] * p["price"], 2),
                              cheaper=None if out["break_even"] is None else p["price"] < out["break_even"]) for p in places[:4]]
    return out
