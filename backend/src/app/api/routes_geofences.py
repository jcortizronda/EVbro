"""Geofence management routes (home, work, charger, electricity tariffs)."""
from __future__ import annotations

import datetime
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser, Geofence, GeofenceEvent
from app.db.session import get_db
from app.i18n import _
from app.security import auth
from app.security.access import space_owner_id
from app.security.throttle import LoginThrottle
from app.services import geocoder, geofence_history, zones
from app.services.electricity_tariffs import get_pvpc_hourly_price, get_time_of_use_period
from app.timeutil import utcnow
from app.validation import RequestModel

router = APIRouter(prefix="/geofences", tags=["Geofences"])


# Bounds of what a geofence takes (security audit of 27-11-2026, E8: nothing had any, and a `NaN` radius or an endless name was
# saved and then broke the list with a 500). The form's slider goes from 25 to 1500 m; prices are €/kWh.
NAME_MAX = 100                       # the column's size
RADIUS_RANGE = (5.0, 50_000.0)
PRICE_MAX = 10.0
COST_MODES = "^(fixed|free|time_of_use|pvpc)$"
PVPC_ZONE_MAX = 30                   # the column's size; an unknown zone is priced as the mainland (electricity_tariffs.pvpc_geo)


class GeofenceCreate(RequestModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_meters: float = Field(default=100.0, ge=RADIUS_RANGE[0], le=RADIUS_RANGE[1])
    notify_enter: bool = True
    notify_exit: bool = True
    is_charging_spot: bool = True
    cost_mode: str = Field(default="fixed", pattern=COST_MODES)
    cost_per_kwh: float = Field(default=0.15, ge=0, le=PRICE_MAX)
    cost_valle: float = Field(default=0.08, ge=0, le=PRICE_MAX)
    cost_llano: float = Field(default=0.14, ge=0, le=PRICE_MAX)
    cost_punta: float = Field(default=0.22, ge=0, le=PRICE_MAX)
    pvpc_zone: str = Field(default="Peninsula", max_length=PVPC_ZONE_MAX)
    cost_margin: float = Field(default=0.0, ge=-PRICE_MAX, le=PRICE_MAX)      # tolls or a discount over the PVPC price
    cost_fallback: float = Field(default=0.15, ge=0, le=PRICE_MAX)


class GeofenceUpdate(RequestModel):
    """Fields not sent, or sent as `null`, are left alone (every column of a geofence needs a value)."""
    name: Optional[str] = Field(default=None, min_length=1, max_length=NAME_MAX)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    radius_meters: Optional[float] = Field(default=None, ge=RADIUS_RANGE[0], le=RADIUS_RANGE[1])
    notify_enter: Optional[bool] = None
    notify_exit: Optional[bool] = None
    is_charging_spot: Optional[bool] = None
    cost_mode: Optional[str] = Field(default=None, pattern=COST_MODES)
    cost_per_kwh: Optional[float] = Field(default=None, ge=0, le=PRICE_MAX)
    cost_valle: Optional[float] = Field(default=None, ge=0, le=PRICE_MAX)
    cost_llano: Optional[float] = Field(default=None, ge=0, le=PRICE_MAX)
    cost_punta: Optional[float] = Field(default=None, ge=0, le=PRICE_MAX)
    pvpc_zone: Optional[str] = Field(default=None, max_length=PVPC_ZONE_MAX)
    cost_margin: Optional[float] = Field(default=None, ge=-PRICE_MAX, le=PRICE_MAX)
    cost_fallback: Optional[float] = Field(default=None, ge=0, le=PRICE_MAX)


class GeofenceOut(BaseModel):
    id: int
    name: str
    latitude: float
    longitude: float
    radius_meters: float
    notify_enter: bool = True
    notify_exit: bool = True
    is_charging_spot: bool = True
    cost_mode: str = "fixed"
    cost_per_kwh: float = 0.15
    cost_valle: float = 0.08
    cost_llano: float = 0.14
    cost_punta: float = 0.22
    pvpc_zone: str = "Peninsula"
    cost_margin: float = 0.0
    cost_fallback: float = 0.15
    created_at: datetime.datetime
    # After creating or editing: past charges and drives now assigned to it (services/geofence_history.py); absent when listing
    applied: Optional[Dict[str, int]] = None

    model_config = ConfigDict(from_attributes=True)


@router.get("", response_model=List[GeofenceOut])
async def list_geofences(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Lists the geofences of this account's space (those of its manager)."""
    stmt = select(Geofence).where(Geofence.owner_id == space_owner_id(user)).order_by(Geofence.name)
    result = await session.execute(stmt)
    return result.scalars().all()


@router.get("/pvpc/current")
async def current_pvpc_info(zone: str = Query("Peninsula", max_length=40), session: AsyncSession = Depends(get_db),
                            user: AppUser = Depends(auth.require_auth)):
    """Returns the current regulated PVPC electricity price and the 2.0TD period in force (on the clock of the caller's space)."""
    now = utcnow()
    period, period_desc = get_time_of_use_period(now, tz=await zones.of_user(session, user))
    price, label = await get_pvpc_hourly_price(now, zone=zone)
    return {
        "timestamp": now.isoformat(),
        "period": period,
        "period_description": period_desc,
        "pvpc_price_kwh": price,
        "pvpc_label": label,
        "zone": zone,
    }


# Address lookups per account (security review of 01-12-2026, S6). The outside geocoder takes one request a second for the whole
# server (services/geocoder.py): one account looping over coordinates kept that turn for itself, the addresses of everybody's trips
# and charges waited behind it, every point stayed 30-180 days in `geocode_cache`, and a block by OpenStreetMap would leave the
# whole server without addresses. Placing a geofence takes a handful of lookups (a search, a few taps on the map): 30 a minute
# and 300 a day leave room for that and stop a loop within a minute.
GEOCODE_PER_MINUTE = LoginThrottle(max_failures=30, window_s=60)
GEOCODE_PER_DAY = LoginThrottle(max_failures=300, window_s=86_400)


def _take_geocode_turn(user: AppUser) -> None:
    """Counts one address lookup of the account, or refuses it with 429 and its Retry-After when it has used up its share."""
    key = f"user:{user.id}"
    wait = max(GEOCODE_PER_MINUTE.retry_after(key), GEOCODE_PER_DAY.retry_after(key))
    if wait:
        if wait > 3600:        # the day's share is used up: in hours (the page shows this text; it could say «Espera 1440 min»)
            detail = _("Demasiadas búsquedas de direcciones hoy. Espera {p0} h y vuelve a probar.", p0=-(-wait // 3600))
        else:
            detail = _("Demasiadas búsquedas de direcciones seguidas. Espera {p0} min y vuelve a probar.", p0=max(1, -(-wait // 60)))
        raise HTTPException(status_code=429, headers={"Retry-After": str(wait)}, detail=detail)
    GEOCODE_PER_MINUTE.record_failure(key)
    GEOCODE_PER_DAY.record_failure(key)


@router.get("/reverse")
async def reverse_geocode_endpoint(lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180),
                                   user: AppUser = Depends(auth.require_auth)):
    """Returns the readable address of some coordinates for the geofence map (the coordinates themselves when there is none)."""
    _take_geocode_turn(user)
    addr = await geocoder.reverse_geocode(lat, lon, max_wait=geocoder.INTERACTIVE_MAX_WAIT_S)
    return {"address": addr or f"{lat:.4f}, {lon:.4f}"}


@router.get("/search-address")
async def search_address_endpoint(q: str = Query(max_length=200), user: AppUser = Depends(auth.require_auth)):
    """Searches addresses or places in the geocoder (services/geocoder.py) to place geofences on the map."""
    _take_geocode_turn(user)
    return await geocoder.search_addresses(q, max_wait=geocoder.INTERACTIVE_MAX_WAIT_S)


@router.post("", response_model=GeofenceOut)
async def create_geofence(req: GeofenceCreate, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Creates a new geofence with support for notices and advanced tariffs (fixed, 2.0TD, PVPC)."""
    gf = Geofence(
        owner_id=space_owner_id(user),
        name=req.name,
        latitude=req.latitude,
        longitude=req.longitude,
        radius_meters=req.radius_meters,
        notify_enter=req.notify_enter,
        notify_exit=req.notify_exit,
        is_charging_spot=req.is_charging_spot,
        cost_mode=req.cost_mode,
        cost_per_kwh=req.cost_per_kwh,
        cost_valle=req.cost_valle,
        cost_llano=req.cost_llano,
        cost_punta=req.cost_punta,
        pvpc_zone=req.pvpc_zone,
        cost_margin=req.cost_margin,
        cost_fallback=req.cost_fallback,
    )
    session.add(gf)
    await session.flush()
    applied = await geofence_history.apply_to_history(session, gf)      # what already happened inside it gets its name and tariff
    await session.commit()
    await session.refresh(gf)
    gf.applied = applied
    return gf


@router.put("/{geofence_id}", response_model=GeofenceOut)
async def update_geofence(
    geofence_id: int, req: GeofenceUpdate, session: AsyncSession = Depends(get_db)
):
    """Updates the settings, notifications or tariffs of an existing geofence."""
    gf = await session.get(Geofence, geofence_id)
    if not gf:
        raise HTTPException(status_code=404, detail="Geocerca no encontrada.")

    update_data = req.model_dump(exclude_unset=True, exclude_none=True)     # a `null` would empty a column that needs a value
    for field, value in update_data.items():
        setattr(gf, field, value)

    await session.flush()
    applied = await geofence_history.apply_to_history(session, gf)      # moved, widened or made a charging spot: the past follows
    await session.commit()
    await session.refresh(gf)
    gf.applied = applied
    return gf


@router.delete("/{geofence_id}")
async def delete_geofence(geofence_id: int, session: AsyncSession = Depends(get_db)):
    """Deletes an existing geofence."""
    gf = await session.get(Geofence, geofence_id)
    if not gf:
        raise HTTPException(status_code=404, detail="Geocerca no encontrada.")
    await session.delete(gf)
    await session.commit()
    return {"status": "ok", "deleted_id": geofence_id}



@router.get("/events/{vin}")
async def list_geofence_events(vin: str, limit: int = Query(50, ge=1, le=500), session: AsyncSession = Depends(get_db)):
    """Latest entries into and exits from geofences, with their time (newest first)."""
    rows = (await session.execute(select(GeofenceEvent).where(GeofenceEvent.vin == vin)
                                  .order_by(GeofenceEvent.timestamp.desc(), GeofenceEvent.id.desc()).limit(limit))).scalars().all()
    return [{"id": e.id, "geofence_id": e.geofence_id, "geofence_name": e.geofence_name, "kind": e.kind,
             "timestamp": e.timestamp.isoformat(), "latitude": e.latitude, "longitude": e.longitude,
             "battery_pct": e.battery_pct, "odometer_km": e.odometer_km} for e in rows]
