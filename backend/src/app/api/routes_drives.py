"""Routes for drive history, GPS tracks, editing and advanced analytics."""
from __future__ import annotations

import bisect
import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy import and_, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.db.models import Drive, DrivePosition, Geofence, TelemetrySnapshot, Vehicle
from app.db.session import get_db
from app.services import fuel_consumption, gpx, periods, places, zones
from app.services.stats import electric_only
from app.services.trip_detector import TripDetector, engine_reported, signed_fuel_litres
from app.validation import RequestModel

router = APIRouter(tags=["Drives"])

# Below these a trip's own kWh/100 km is not given as a figure, only as an estimate with its range (calculations audit A15): one
# battery point either way is ±20 % on 5 points, and much more on a 2 km trip (simulated at 20 kWh/100 km: 2.5 km read 11.5-34.5)
TRIP_CONSUMPTION_MIN_POINTS = 5.0
TRIP_CONSUMPTION_MIN_KM = 5.0
# A trip's l/100 km (Consumo Combinado): the tank gauge is read in whole points and lags about half a point behind the engine, so a
# trip carries up to a point either way (analysis of 05-12-2026 with the server's data; docs/stats.md, «Cuánto vale una cifra»). Below 3 points or 10 km
# there is no figure (8 km and 1 point read 13 l/100 km and more); below 10 points it is an estimate with the range of a point.
TRIP_FUEL_MIN_POINTS = 3.0
TRIP_FUEL_EXACT_POINTS = 10.0
TRIP_FUEL_MIN_KM = 10.0


class DriveUpdate(RequestModel):
    """A drive corrected by hand. The bounds are wide (a trip's figures can be odd: a used % below zero after regenerating
    downhill), but finite: an endless text or a `NaN` distance broke the history (security audit of 27-11-2026, E8)."""
    start_address: Optional[str] = Field(default=None, max_length=255)
    end_address: Optional[str] = Field(default=None, max_length=255)
    distance_km: Optional[float] = Field(default=None, ge=0, le=20_000)
    duration_seconds: Optional[int] = Field(default=None, ge=0, le=30 * 86400)
    speed_avg_kmh: Optional[float] = Field(default=None, ge=0, le=500)
    speed_max_kmh: Optional[float] = Field(default=None, ge=0, le=500)
    start_battery_pct: Optional[float] = Field(default=None, ge=0, le=100)
    end_battery_pct: Optional[float] = Field(default=None, ge=0, le=100)
    battery_used_pct: Optional[float] = Field(default=None, ge=-100, le=100)
    energy_consumed_kwh: Optional[float] = Field(default=None, ge=-1000, le=1000)
    start_fuel: Optional[float] = Field(default=None, ge=0, le=1000)
    end_fuel: Optional[float] = Field(default=None, ge=0, le=1000)
    fuel_used_l: Optional[float] = Field(default=None, ge=-1000, le=1000)
    outside_temp_avg: Optional[float] = Field(default=None, ge=-80, le=80)
    max_power_kw: Optional[float] = Field(default=None, ge=-2000, le=2000)
    climate_used: Optional[bool] = None
    notes: Optional[str] = Field(default=None, max_length=2000)


def _trip_petrol(d: Drive, dist: float, fuel_l: float, only_ev: Optional[bool]):
    """A trip's Consumo Combinado as `(figure, estimate, [low, high])`: the figure from `TRIP_FUEL_EXACT_POINTS` tank points, an
    estimate with the range of one point either way below, nothing on an electric trip (its point is the gauge wobbling), under
    `TRIP_FUEL_MIN_KM` or `TRIP_FUEL_MIN_POINTS`. Litres typed by hand (no tank levels) are taken as they are."""
    if fuel_l <= 0 or dist < TRIP_FUEL_MIN_KM or only_ev is True:
        return None, None, None
    if d.start_fuel is None or d.end_fuel is None:
        return round(fuel_l / dist * 100.0, 2), None, None
    points = d.start_fuel + (d.fuel_refuelled_pct or 0.0) - d.end_fuel
    if points < TRIP_FUEL_MIN_POINTS:
        return None, None, None
    value = round(fuel_l / dist * 100.0, 1)
    if points >= TRIP_FUEL_EXACT_POINTS:
        return round(fuel_l / dist * 100.0, 2), None, None
    per_point = fuel_l / points
    return None, value, [round((points - 1) * per_point / dist * 100.0, 1), round((points + 1) * per_point / dist * 100.0, 1)]


def format_drive_dict(d: Drive) -> Dict[str, Any]:
    """Formats a drive with every computed consumption and efficiency metric."""
    dist = d.distance_km or 0.0
    energy_kwh = d.energy_consumed_kwh or 0.0
    fuel_l = d.fuel_used_l or 0.0

    # Wh/km or kWh/100km
    # Not for trips that used the petrol engine: it charges the battery on the way, so the battery points spent understate the
    # cost of driving (services/stats.py, `counts_for_ev_consumption`)
    only_ev = electric_only(d)
    measured = dist > 0.1 and energy_kwh > 0 and only_ev is not False
    # With fewer than 5 battery points or 5 km the figure is an estimate: it comes as `consumption_kwh_100km_approx` with the range
    # of one battery point either way, and the plain figure stays empty (calculations audit A15)
    points = d.battery_used_pct
    # (a trip without its battery points, energy typed by hand, is judged by its km alone)
    reliable = measured and dist >= TRIP_CONSUMPTION_MIN_KM and (not points or points >= TRIP_CONSUMPTION_MIN_POINTS)
    consumption_wh_km = round((energy_kwh * 1000.0) / dist, 1) if reliable else None
    approx, spread = None, None
    if measured and not reliable:
        approx = round(energy_kwh / dist * 100.0, 1)
        if points:
            per_point = energy_kwh / points
            spread = [round(max(0.0, points - 1) * per_point / dist * 100.0, 1), round((points + 1) * per_point / dist * 100.0, 1)]
    consumption_l_100km, fuel_approx, fuel_spread = _trip_petrol(d, dist, fuel_l, only_ev)


    return {
        "id": d.id,
        "vin": d.vin,
        "start_time": d.start_time.isoformat() if d.start_time else None,
        "end_time": d.end_time.isoformat() if d.end_time else None,
        "start_address": d.start_address or "Origen no identificado",
        "end_address": d.end_address or "Destino no identificado",
        # Whether the cloud placed the car at the start or the end: without it the trip has no route (some cars never get a
        # position). The web hides «Ver trazado» and GPX by this; it used to look for coordinates the list never sent (09-11-2026).
        "has_position": d.start_lat is not None or d.end_lat is not None,
        "duration_seconds": d.duration_seconds or 0,
        "duration_min": round((d.duration_seconds or 0) / 60.0, 1),
        "distance_km": round(dist, 1),
        "start_battery_pct": d.start_battery_pct,
        "end_battery_pct": d.end_battery_pct,
        "battery_used_pct": d.battery_used_pct,
        "energy_consumed_kwh": d.energy_consumed_kwh,
        "energy_consumed_wh": round(energy_kwh * 1000.0, 1) if energy_kwh else None,
        "start_fuel": d.start_fuel,
        "end_fuel": d.end_fuel,
        "fuel_used_l": d.fuel_used_l,
        "fuel_refuelled_pct": d.fuel_refuelled_pct or 0.0,
        "outside_temp_avg": d.outside_temp_avg,
        "speed_avg_kmh": d.speed_avg_kmh or 0.0,
        "speed_max_kmh": d.speed_max_kmh or 0.0,
        "max_power_kw": d.max_power_kw or 0.0,
        "climate_used": d.climate_used or False,
        "notes": d.notes or "",
        "consumption_wh_km": consumption_wh_km,
        "electric_only": only_ev,
        "consumption_l_100km": consumption_l_100km,
        "consumption_l_100km_approx": fuel_approx,       # below 10 tank points: an estimate, with its range below
        "consumption_l_100km_range": fuel_spread,
        "consumption_kwh_100km": round(consumption_wh_km / 10.0, 1) if consumption_wh_km else None,
        "consumption_kwh_100km_approx": approx,          # below 5 points or 5 km: an estimate, with its range below
        "consumption_kwh_100km_range": spread,
        "is_incomplete": d.end_time is None,
        "start_estimated": bool(d.start_estimated),
        "unseen": bool(d.unseen),        # built from the readings before and after it: estimated times, no route
    }


@router.get("/vehicles/{vin}/drives")
async def list_vehicle_drives(
    vin: str,
    geofence_id: Optional[int] = Query(None),
    location: Optional[str] = Query(None),
    min_distance: Optional[float] = Query(None, ge=0, le=1_000_000),
    min_speed: Optional[float] = Query(None, ge=0, le=1000),
    period: Optional[str] = Query("all"),
    frm: Optional[str] = Query(None, alias="from", max_length=10),
    to: Optional[str] = Query(None, max_length=10),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    summary: Optional[bool] = Query(None),
    session: AsyncSession = Depends(get_db),
):
    """Lists drives with advanced filters and the totals of the period. `summary=false` leaves out the summary and the month
    totals (they read every filtered drive); by default they come, except for the latest drive alone (`limit=1` from the start,
    the home page's «Último viaje»: performance audit B1), which gets `summary: null` and no months."""
    filters = [Drive.vin == vin]

    # filter by geofence
    if geofence_id:
        filters.append(or_(Drive.start_geofence_id == geofence_id, Drive.end_geofence_id == geofence_id))

    # search filter by location
    if location and location.strip():
        term = f"%{location.strip()}%"
        filters.append(or_(Drive.start_address.ilike(term), Drive.end_address.ilike(term)))

    # minimum distance filter
    if min_distance is not None and min_distance > 0:
        filters.append(Drive.distance_km >= min_distance)

    # minimum speed filter
    if min_speed is not None and min_speed > 0:
        filters.append(Drive.speed_max_kmh >= min_speed)

    # period filter: preset or range (services/periods.py); start_date/end_date are kept for compatibility
    if period in periods.PRESETS or frm or to:
        filters.append(periods.condition(Drive.start_time, periods.resolve(period if period in periods.PRESETS else None, frm, to,
                                                                           tz=await zones.of_vin(session, vin))))
    elif start_date:
        try:
            s_dt = datetime.datetime.fromisoformat(start_date)
            filters.append(Drive.start_time >= s_dt)
        except ValueError:                 # a date that does not parse is ignored
            pass
        if end_date:
            try:
                e_dt = datetime.datetime.fromisoformat(end_date)
                filters.append(Drive.start_time <= e_dt)
            except ValueError:
                pass

    # The summary and the month totals need every filtered drive, but only seven columns; the page itself (30) and the incomplete
    # drives are read whole, with LIMIT/OFFSET in SQL. Formatting every drive to cut 30 of them in Python took ~100 ms with 3,000
    # drives, on the event loop (performance audit of 27-11-2026, B1). Still ORM selects of Drive: history_view's criteria apply.
    if summary is None:
        summary = not (limit == 1 and offset == 0)
    light_cols = load_only(Drive.id, Drive.start_time, Drive.end_time, Drive.distance_km, Drive.energy_consumed_kwh, Drive.fuel_used_l,
                           Drive.duration_seconds, Drive.start_fuel, Drive.end_fuel, Drive.fuel_refuelled_pct, Drive.engine_seen,
                           Drive.start_ev_odometer, Drive.end_ev_odometer, Drive.vin,      # both odometers: Consumo HEV
                           Drive.start_odometer, Drive.end_odometer,
                           Drive.start_battery_pct, Drive.end_battery_pct, Drive.battery_used_pct)   # Consumo EV's points
    tank, capacity = ((await session.execute(select(Vehicle.fuel_tank_liters, Vehicle.battery_capacity_kwh)
                                             .where(Vehicle.vin == vin))).first() or (None, None)) if summary else (None, None)
    complete = (await session.execute(select(Drive).options(light_cols).where(and_(*filters), Drive.end_time.isnot(None))
                                      .order_by(desc(Drive.start_time)))).scalars().all() if summary else []

    total_energy_kwh = 0.0
    total_fuel_l = 0.0
    total_duration_sec = 0
    total_distance_km = 0.0

    for d in complete:
        total_energy_kwh += (d.energy_consumed_kwh or 0.0)
        total_fuel_l += signed_fuel_litres(d, tank)          # the wobble cancels out over the period (calculations A10)
        total_duration_sec += (d.duration_seconds or 0)
        total_distance_km += (d.distance_km or 0.0)

    # averages for the period summary banner, with the same rules as Estadísticas and Energía (services/fuel_consumption.py), so
    # the same period gives the same figures: Consumo EV over the fully electric drives, HEV and combinado over the tank points
    ev = fuel_consumption.ev_figure(complete, capacity)
    avg_wh_km = ev["wh_per_km"] if ev["wh_per_km"] is not None else 0.0
    total_fuel_l = max(0.0, total_fuel_l)
    petrol = fuel_consumption.petrol_figures(complete, tank)

    # the page over the complete drives, and the incomplete ones (a few), read whole (populate_existing: the light rows above are
    # the same objects in this session)
    page = (await session.execute(select(Drive).where(and_(*filters), Drive.end_time.isnot(None))
                                  .order_by(desc(Drive.start_time), desc(Drive.id)).offset(offset).limit(limit + 1)
                                  .execution_options(populate_existing=True))).scalars().all()
    has_more = len(page) > limit                 # one row more than the page says whether there are more, without counting them all
    page = page[:limit]
    incomplete = (await session.execute(select(Drive).where(and_(*filters), Drive.end_time.is_(None)).order_by(desc(Drive.start_time))
                                        .execution_options(populate_existing=True))).scalars().all()
    paginated_drives = [format_drive_dict(d) for d in page]
    incomplete_drives = [format_drive_dict(d) for d in incomplete]
    complete_drives = complete

    return {
        "summary": None if not summary else {
            "total_energy_kwh": round(total_energy_kwh, 2),
            "total_fuel_l": round(total_fuel_l, 2),
            "total_duration_seconds": total_duration_sec,
            "total_duration_hours": round(total_duration_sec / 3600.0, 1),
            "total_duration_days": round(total_duration_sec / 86400.0, 1),
            "total_distance_km": round(total_distance_km, 1),
            "avg_consumption_wh_km": avg_wh_km,
            "avg_consumption_approx": ev["kwh_per_100km_approx"],                     # fewer than 10 battery points: «≈»
            "avg_fuel_consumption_l_100km": petrol["l_per_100km_combined"],
            "avg_fuel_consumption_approx": petrol["l_per_100km_combined_approx"],
            "avg_fuel_hev_l_100km": petrol["l_per_100km_hev"],
            "avg_fuel_hev_approx": petrol["l_per_100km_hev_approx"],
            "count": len(complete_drives),
        },
        "drives": paginated_drives,
        "has_more": has_more,
        "months": _month_totals(complete, tank, await zones.of_vin(session, vin)) if summary else [],
        "incomplete_drives": incomplete_drives,
    }


def _month_totals(drives: list[Drive], tank: Optional[float] = None, tz=None) -> list[Dict[str, Any]]:
    """Totals per local calendar month (newest first) for the month headers of the trip list; they cover every
    filtered trip, not only the page on screen. `tz`: the zone of the car's owner (the server's when not given)."""
    tz = tz or zones.server()
    months: Dict[str, Dict[str, Any]] = {}
    for d in drives:
        key = d.start_time.replace(tzinfo=datetime.timezone.utc).astimezone(tz).strftime("%Y-%m")
        m = months.setdefault(key, {"month": key, "count": 0, "distance_km": 0.0, "energy_kwh": 0.0, "fuel_l": 0.0})
        m["count"] += 1
        m["distance_km"] += d.distance_km or 0.0
        m["energy_kwh"] += d.energy_consumed_kwh or 0.0
        m["fuel_l"] += signed_fuel_litres(d, tank)
    for m in months.values():
        m["fuel_l"] = max(0.0, m["fuel_l"])
        for k in ("distance_km", "energy_kwh", "fuel_l"):
            m[k] = round(m[k], 1)
    return sorted(months.values(), key=lambda m: m["month"], reverse=True)


@router.get("/drives/{drive_id}")
async def get_drive_details(drive_id: int, session: AsyncSession = Depends(get_db)):
    """Gets the full details of a drive."""
    drive = await session.get(Drive, drive_id)
    if not drive:
        raise HTTPException(status_code=404, detail="Viaje no encontrado.")
    return format_drive_dict(drive)


@router.put("/drives/{drive_id}")
async def update_drive(drive_id: int, req: DriveUpdate, session: AsyncSession = Depends(get_db)):
    """Edits and corrects any field of a drive (addresses, km, consumption, notes)."""
    drive = await session.get(Drive, drive_id)
    if not drive:
        raise HTTPException(status_code=404, detail="Viaje no encontrado.")

    data = req.model_dump(exclude_unset=True) if hasattr(req, "model_dump") else req.dict(exclude_unset=True)
    for field, val in data.items():
        setattr(drive, field, val)

    await session.commit()
    await session.refresh(drive)
    return format_drive_dict(drive)


@router.post("/drives/{drive_id}/close")
async def close_open_drive(drive_id: int, session: AsyncSession = Depends(get_db)):
    """Closes a trip left open with what EVbro stored of it (the last reading in motion, the km of the odometer, the battery): the
    user does not have to know or type them. A closed trip is returned as it is (29-11-2026: «Corregir / Cerrar» only edited the
    figures and could not close a trip; users with the car in an underground garage had trips open for days)."""
    drive = await session.get(Drive, drive_id)
    if not drive:
        raise HTTPException(status_code=404, detail="Viaje no encontrado.")
    if drive.end_time is not None:
        return format_drive_dict(drive)
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == drive.vin))).scalar_one()
    closed = await TripDetector.close_from_history(session, vehicle, drive)
    await session.commit()
    if closed is None:
        return {"id": drive_id, "deleted": True}
    await session.refresh(closed)
    return format_drive_dict(closed)


@router.delete("/drives/{drive_id}")
async def delete_drive(drive_id: int, session: AsyncSession = Depends(get_db)):
    """Deletes a drive from the history."""
    drive = await session.get(Drive, drive_id)
    if not drive:
        raise HTTPException(status_code=404, detail="Viaje no encontrado.")
    await session.delete(drive)
    await session.commit()
    return {"status": "ok", "deleted_id": drive_id}


# A point without its own fuel level (kept on the point since 13-12-2026; never on a GPS fix) takes that of the car's reading
# nearest in time, no further than this: the gauge moves a point every several kilometres, and readings come every minute or so
FUEL_READING_REACH = datetime.timedelta(minutes=5)


async def _fuel_along(session: AsyncSession, drive: Drive, positions: List[DrivePosition]) -> List[Optional[float]]:
    """The fuel level (%) at each point of a drive: the point's own, or that of the nearest reading still kept; None without either."""
    levels: List[Optional[float]] = [p.fuel_pct for p in positions]
    missing = [i for i, level in enumerate(levels) if level is None]
    if not missing:
        return levels
    first, last = positions[missing[0]].timestamp, positions[missing[-1]].timestamp
    readings = (await session.execute(
        select(TelemetrySnapshot.timestamp, TelemetrySnapshot.fuel_level)
        .where(TelemetrySnapshot.vin == drive.vin, TelemetrySnapshot.fuel_level.is_not(None),
               TelemetrySnapshot.timestamp >= first - FUEL_READING_REACH, TelemetrySnapshot.timestamp <= last + FUEL_READING_REACH)
        .order_by(TelemetrySnapshot.timestamp))).all()
    if not readings:
        return levels
    times = [r.timestamp for r in readings]
    for i in missing:
        at = positions[i].timestamp
        after = bisect.bisect_left(times, at)
        near = min((j for j in (after - 1, after) if 0 <= j < len(times)), key=lambda j: abs(times[j] - at))
        if abs(times[near] - at) <= FUEL_READING_REACH:
            levels[i] = readings[near].fuel_level
    return levels


async def _engine_along(session: AsyncSession, drive: Drive, positions: List[DrivePosition]) -> List[Optional[bool]]:
    """Whether the petrol engine was on at each point of a drive: the point's own (kept since 15-12-2026), or what the car's reading
    nearest in time said, within FUEL_READING_REACH, while it is kept; None when neither says. The chart of the trip marks it. An
    electric car has no petrol engine: nothing, whatever its cloud says (`Vehicle.has_tank`)."""
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == drive.vin))).scalar_one_or_none()
    if vehicle is not None and not vehicle.has_tank:
        return [None] * len(positions)
    states: List[Optional[bool]] = [p.engine_on for p in positions]
    missing = [i for i, state in enumerate(states) if state is None]
    if not missing:
        return states
    first, last = positions[missing[0]].timestamp, positions[missing[-1]].timestamp
    rows = (await session.execute(
        select(TelemetrySnapshot.timestamp, TelemetrySnapshot.raw_data)
        .where(TelemetrySnapshot.vin == drive.vin,
               TelemetrySnapshot.timestamp >= first - FUEL_READING_REACH, TelemetrySnapshot.timestamp <= last + FUEL_READING_REACH)
        .order_by(TelemetrySnapshot.timestamp))).all()
    readings = [(r.timestamp, said) for r in rows if (said := engine_reported(r.raw_data)) is not None]
    if not readings:
        return states
    times = [at for at, _ in readings]
    for i in missing:
        at = positions[i].timestamp
        after = bisect.bisect_left(times, at)
        near = min((j for j in (after - 1, after) if 0 <= j < len(times)), key=lambda j: abs(times[j] - at))
        if abs(times[near] - at) <= FUEL_READING_REACH:
            states[i] = readings[near][1]
    return states


@router.get("/drives/{drive_id}/track")
async def get_drive_track(drive_id: int, session: AsyncSession = Depends(get_db)):
    """Gets the detailed GPS track (GeoJSON LineString and points) of a drive."""
    drive = await session.get(Drive, drive_id)
    if not drive:
        raise HTTPException(status_code=404, detail="Viaje no encontrado.")

    stmt = select(DrivePosition).where(DrivePosition.drive_id == drive_id).order_by(DrivePosition.timestamp)
    result = await session.execute(stmt)
    positions = result.scalars().all()

    coordinates = [[p.longitude, p.latitude] for p in positions]
    fuel = await _fuel_along(session, drive, positions)
    engine = await _engine_along(session, drive, positions)
    points = [
        {
            "lat": p.latitude,
            "lon": p.longitude,
            "alt": p.altitude,
            "speed": p.speed_kmh,
            "battery": p.battery_pct,
            "fuel": fuel[i],
            "engine": engine[i],
            "ts": p.timestamp.isoformat(),
        }
        for i, p in enumerate(positions)
    ]

    geojson = {
        "type": "Feature",
        "geometry": {
            "type": "LineString",
            "coordinates": coordinates,
        },
        "properties": {
            "drive_id": drive.id,
            "distance_km": drive.distance_km,
            "duration_s": drive.duration_seconds,
            "speed_max": drive.speed_max_kmh,
            "speed_avg": drive.speed_avg_kmh,
        },
    }

    return {
        "geojson": geojson,
        "points": points,
    }


@router.get("/drives/{drive_id}/gpx")
async def get_drive_gpx(drive_id: int, session: AsyncSession = Depends(get_db)):
    """The drive's track as a GPX 1.1 file (download)."""
    drive = await session.get(Drive, drive_id)
    if not drive:
        raise HTTPException(status_code=404, detail="Viaje no encontrado.")
    positions = (await session.execute(
        select(DrivePosition).where(DrivePosition.drive_id == drive_id).order_by(DrivePosition.timestamp))).scalars().all()
    if not positions:
        raise HTTPException(status_code=404, detail="Este viaje no tiene puntos de ruta guardados.")
    # the day in the file's name: the owner's local day (it was the UTC day until the 30-11-2026)
    tz = await zones.of_vin(session, drive.vin)
    started = drive.start_time.replace(tzinfo=datetime.timezone.utc).astimezone(tz)
    day = started.strftime("%Y-%m-%d")
    name = f"Viaje {day}" + (f" · {drive.start_address} → {drive.end_address}" if drive.start_address and drive.end_address else "")
    body = gpx.build_gpx(name, positions, description=f"{drive.distance_km or 0:.1f} km")
    return Response(content=body, media_type="application/gpx+xml",
                    headers={"Content-Disposition": f'attachment; filename="evbro-viaje-{drive_id}-{day}.gpx"'})


@router.get("/vehicles/{vin}/places")
async def get_frequent_places(vin: str, limit: int = Query(8, ge=1, le=30), session: AsyncSession = Depends(get_db)):
    """Where the drives end most often: by geofence, and elsewhere grouped within 150 m (services/places.py)."""
    # only the columns the grouping reads: whole rows of every trip ever (with their JSON) for eight places (performance audit B1)
    drives = (await session.execute(select(Drive).options(load_only(Drive.id, Drive.start_time, Drive.end_time, Drive.end_lat, Drive.end_lon,
                                                                    Drive.end_address, Drive.end_geofence_id))
                                    .where(Drive.vin == vin, Drive.end_time.is_not(None)))).scalars().all()
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    geofences = (await session.execute(select(Geofence).where(Geofence.owner_id == vehicle.owner_id))).scalars().all() if vehicle else []
    return {"places": places.frequent_places(drives, limit=limit, geofences=geofences)}
