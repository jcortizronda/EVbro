"""Fuel stations near the car (or near a point the user gives) with the price of one fuel: Repostajes → «Gasolineras cercanas».

The lists are each country's official one (Spain, France, Italy and Portugal: services/fuel_stations.py). The route hangs from the car so `security/access.py` asks for «view» on it,
and without a point it uses the car's last known position.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Vehicle
from app.db.session import get_db
from app.i18n import _
from app.services import fuel_discounts, fuel_history, fuel_stations
from app.timeutil import utcnow

router = APIRouter(tags=["Fuel stations"])


@router.get("/vehicles/{vin}/fuel-stations")
async def fuel_stations_near(vin: str,
                             lat: Optional[float] = Query(None, ge=-90, le=90), lon: Optional[float] = Query(None, ge=-180, le=180),
                             radius_km: float = Query(5.0, gt=0, le=25), fuel: str = Query(fuel_stations.DEFAULT_FUEL, max_length=80),
                             limit: int = Query(80, ge=1, le=200), session: AsyncSession = Depends(get_db)):
    """The stations within `radius_km` that sell `fuel`, nearest first, with its price (after the space's discounts); the cheapest
    and dearest of them. `fuel` may name several, separated by commas (the boxes ticked in the page): each station shows the first
    of them it sells, in FUELS order."""
    chosen = [f.strip() for f in fuel.split(",") if f.strip()]
    if not chosen or len(chosen) > len(fuel_stations.FUELS) or any(f not in fuel_stations.FUELS for f in chosen):
        raise HTTPException(status_code=422, detail=_("Combustible no válido."))
    if (lat is None) != (lon is None):
        raise HTTPException(status_code=422, detail=_("Indica la latitud y la longitud."))
    if not settings.FUEL_PRICES_ENABLED:
        raise HTTPException(status_code=409, detail=_("Los precios de las gasolineras están desactivados en este servidor."))
    origin = "point"
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    if lat is None:
        if vehicle.latitude is None or vehicle.longitude is None:
            raise HTTPException(status_code=409, detail=_("Todavía no se conoce la posición del coche."))
        lat, lon, origin = vehicle.latitude, vehicle.longitude, "car"
    try:
        all_stations, had = await fuel_stations.stations_around(lat, lon, radius_km, wait=False)
    except fuel_stations.Unavailable:
        raise HTTPException(status_code=502, detail=_("No se pudo descargar la lista de precios de las gasolineras. Inténtalo dentro de un rato.")) from None
    found = fuel_stations.nearby(all_stations, lat, lon, radius_km, chosen, limit)
    # how many stations sell each petrol here: in France 95 E10 is the usual one and few sell 95 E5 (3 of 31 in central Paris on
    # 07-12-2026), so the page suggests the one with many more
    counts = {f: len(fuel_stations.nearby(all_stations, lat, lon, radius_km, f, 1000)) for f in fuel_stations.FUELS}
    # the space's brand discounts: `price` is what this account pays, `list_price` the sign's when a discount took something off
    discounts = await fuel_discounts.for_space(session, vehicle.owner_id)
    for s in found:
        net, used = fuel_discounts.best(s["price"], s["name"], discounts)
        if used is not None:
            s.update(price=net, list_price=s["price"], discount=used.text())
    prices = [s["price"] for s in found]
    # `sources`: who publishes each list in use (the page names them); `fetched_at`/`source_time` of the first, as before
    sources = [fuel_stations.info(code) for code in had]
    first = sources[0] if sources else {"fetched_at": None, "source_time": None}
    return {"center": {"lat": lat, "lon": lon, "from": origin}, "fuel": chosen[0], "chosen": [f for f in fuel_stations.FUELS if f in chosen],
            "fuels": list(fuel_stations.FUELS), "radius_km": radius_km,
            "stations": found, "cheapest": min(prices) if prices else None, "dearest": max(prices) if prices else None,
            "sources": sources, "covered": bool(fuel_stations.countries_at(lat, lon, radius_km)), "counts": counts,
            "fetched_at": first["fetched_at"], "source_time": first["source_time"]}


def _country_of(station_id: str) -> str:
    prefix = station_id.split(":", 1)[0] if ":" in station_id else "es"
    return prefix if prefix in fuel_stations.COUNTRIES else "es"


@router.get("/vehicles/{vin}/fuel-history")
async def fuel_price_history(vin: str, fuel: str = Query(fuel_stations.DEFAULT_FUEL), station: Optional[str] = Query(None, max_length=40),
                             lat: Optional[float] = Query(None, ge=-90, le=90), lon: Optional[float] = Query(None, ge=-180, le=180),
                             days: int = Query(90, ge=7, le=400), session: AsyncSession = Depends(get_db)):
    """The price history (services/fuel_history.py) of the zone of a station, or of the zone around the car (or a point): its
    cheapest and median price each day, and the station's own line when it has one. The zone is the one of the given station, or of
    the station nearest to the point."""
    if fuel not in fuel_stations.FUELS:
        raise HTTPException(status_code=422, detail=_("Combustible no válido."))
    if (lat is None) != (lon is None):
        raise HTTPException(status_code=422, detail=_("Indica la latitud y la longitud."))
    if not settings.FUEL_PRICES_ENABLED:
        raise HTTPException(status_code=409, detail=_("Los precios de las gasolineras están desactivados en este servidor."))
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    chosen = None
    try:
        if station:
            chosen = next((s for s in await fuel_stations.stations(wait=False, country=_country_of(station)) if s.id == station), None)
        else:
            if lat is None:
                lat, lon = vehicle.latitude, vehicle.longitude
            if lat is not None and lon is not None:
                around, _had = await fuel_stations.stations_around(lat, lon, 10.0, wait=False)
                # the nearest station within 10 km, whatever its list: its zone or none. Taking the nearest one WITH a zone gave a
                # car in western Spain the district of Beja (Portugal) while Spain's saved list had no provinces (07-12-2026)
                close = [s for s in around if fuel_stations.distance_km(lat, lon, s.lat, s.lon) <= 10.0]
                chosen = min(close, key=lambda s: fuel_stations.distance_km(lat, lon, s.lat, s.lon), default=None)
    except fuel_stations.Unavailable:
        raise HTTPException(status_code=502, detail=_("No se pudo descargar la lista de precios de las gasolineras. Inténtalo dentro de un rato.")) from None
    if chosen is None or not chosen.zone:
        return {"fuel": fuel, "zone": None, "station": None}
    out = await fuel_history.history(session, chosen.country, chosen.zone, fuel, station, days, fuel_history.local_day(utcnow()))
    if out["station"] is not None:
        out["station"]["name"] = chosen.name or chosen.address
    return {"fuel": fuel, **out}
