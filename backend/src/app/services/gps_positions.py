"""What a GPS fix from Traccar does: it is stored, it updates the link's "last seen", and it feeds the drives.

Two modes per car (`TraccarLink.build_trips`):
  * **Trazado** («track», connected cars): the fix only enriches the open drive's track; the car's own telemetry decides when a drive
    starts and ends (services/trip_detector.py).
  * **Viajes** («trips», cars without an Ebro account, or whose cloud gives no position): the GPS builds the drives. A drive opens with
    the first fix in motion (Traccar's `motion` attribute, or speed above `MOVING_KMH`); it closes when the car has been still
    for `stop_minutes` within `STOP_RADIUS_M` of the first still fix, and the end time is that first still fix (not the moment
    we noticed). A gap longer than `stop_minutes` between fixes closes the drive at the last fix and a new one opens if the car
    reappears moving somewhere else. Distance is the GPS distance of the track; addresses and geofences as in the car detector.

Many trackers go to sleep a couple of minutes after the car stops and send nothing more until it moves again, so the «still for
`stop_minutes`» rule never gets its fixes. `close_silent_drives` (run every minute by the Traccar hub) closes a drive whose
tracker has been silent for longer than `stop_minutes`: it ends where the car stopped, at the first fix of that final stop.
"""
from __future__ import annotations

import datetime
import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Drive, DrivePosition, GpsPosition, TraccarLink, Vehicle
from app.services import vehicle_runtime
from app.services.geofence import find_geofence, haversine_distance_meters, reverse_geocode
from app.services.traccar import Fix
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)
MOVING_KMH = 3.0
STOP_RADIUS_M = 50.0
MIN_DRIVE_M = 150.0                     # shorter "drives" (a GPS wobble while parked) are discarded
MAX_ACCURACY_M = 50.0                   # a fix less precise than this does not count for the distance (calculations audit A20)



def _mem(vin: str) -> vehicle_runtime.GpsState:
    """What this module remembers about the car (its open trip, its last fix, the start of its stop): its section of the car's
    memory (services/vehicle_runtime.py)."""
    return vehicle_runtime.of(vin).gps


def _stopped(fix) -> bool:
    """Known to be still: Traccar's `motion` says so, or the speed is known and at walking pace or below. Unknown is not still (a
    tracker that sends no speed would otherwise measure no distance at all)."""
    if fix.motion is not None:
        return not fix.motion
    return fix.speed_kmh is not None and fix.speed_kmh <= MOVING_KMH


def track_meters(fixes) -> float:
    """The distance of a GPS track (calculations audit A20): fixes less precise than MAX_ACCURACY_M are left out (the next good one
    joins the previous good one), and a stretch between two still fixes adds nothing, because the GPS wanders a few metres while
    the car stands. `fixes` in time order, each with `latitude`, `longitude`, `speed_kmh`, `motion` and `accuracy_m` (None =
    unknown, kept). Example: 1 km driven, then 10 still fixes 15 m apart from each other: 1,000 m, not 1,135."""
    good = [f for f in fixes if f.accuracy_m is None or f.accuracy_m <= MAX_ACCURACY_M]
    return sum(haversine_distance_meters(a.latitude, a.longitude, b.latitude, b.longitude)
               for a, b in zip(good, good[1:], strict=False) if not (_stopped(a) and _stopped(b)))


def is_moving(fix: Fix) -> bool:
    if fix.motion is not None:
        return bool(fix.motion)
    return (fix.speed_kmh or 0.0) > MOVING_KMH


async def handle_fix(session: AsyncSession, vin: str, fix: Fix) -> None:
    link = (await session.execute(select(TraccarLink).where(TraccarLink.vin == vin))).scalar_one_or_none()
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if link is None or vehicle is None:
        return
    last = _mem(vin).last_fix
    if last is not None and fix.timestamp <= last.timestamp:         # Traccar re-sends the last fix on connect: not twice
        return
    if link.last_position_at is not None and fix.timestamp <= link.last_position_at and last is None:
        _mem(vin).last_fix = fix                                              # after a restart: remember it, do not store it again
        return
    session.add(GpsPosition(vin=vin, timestamp=fix.timestamp, latitude=fix.latitude, longitude=fix.longitude, altitude=fix.altitude,
                            speed_kmh=fix.speed_kmh, course=fix.course, accuracy_m=fix.accuracy_m, ignition=fix.ignition,
                            motion=fix.motion, battery_pct=fix.battery_pct))
    link.last_position_at = fix.timestamp
    link.last_latitude, link.last_longitude = fix.latitude, fix.longitude
    link.last_error = None
    if link.build_trips:
        await _build_trips(session, vehicle, link, fix)
    else:
        await _enrich_open_drive(session, vin, fix)
    _mem(vin).last_fix = fix
    await session.commit()


async def _enrich_open_drive(session: AsyncSession, vin: str, fix: Fix) -> None:
    open_id = (await session.execute(
        select(Drive.id).where(Drive.vin == vin, Drive.end_time.is_(None)).order_by(Drive.start_time.desc()).limit(1))).scalar_one_or_none()
    if open_id is not None:
        session.add(_position(open_id, fix))


def _position(drive_id: int, fix: Fix) -> DrivePosition:
    return DrivePosition(drive_id=drive_id, timestamp=fix.timestamp, latitude=fix.latitude, longitude=fix.longitude, altitude=fix.altitude,
                         heading=fix.course, speed_kmh=fix.speed_kmh or 0.0)


async def _open_drive_id(session: AsyncSession, vin: str) -> Optional[int]:
    if _mem(vin).open_drive is not None:
        return _mem(vin).open_drive
    row = (await session.execute(
        select(Drive.id).where(Drive.vin == vin, Drive.end_time.is_(None)).order_by(Drive.start_time.desc()).limit(1))).scalar_one_or_none()
    if row is not None:
        _mem(vin).open_drive = row
    return row


async def _build_trips(session: AsyncSession, vehicle: Vehicle, link: TraccarLink, fix: Fix) -> None:
    vin = vehicle.vin
    stop_after = datetime.timedelta(minutes=max(1, link.stop_minutes or 5))
    moving = is_moving(fix)
    open_id = await _open_drive_id(session, vin)
    last = _mem(vin).last_fix

    # A long silence ends the drive where the car was last seen
    if open_id is not None and last is not None and fix.timestamp - last.timestamp > stop_after:
        await _close(session, vehicle, open_id, last.timestamp, last.latitude, last.longitude)
        open_id = None

    if open_id is None:
        if moving:
            open_id = await _open(session, vehicle, fix)
        return

    session.add(_position(open_id, fix))
    if moving:
        _mem(vin).still_since = None
        return
    since = _mem(vin).still_since
    if since is None or haversine_distance_meters(since[1], since[2], fix.latitude, fix.longitude) > STOP_RADIUS_M:
        _mem(vin).still_since = (fix.timestamp, fix.latitude, fix.longitude)
        return
    if fix.timestamp - since[0] >= stop_after:
        await _close(session, vehicle, open_id, since[0], since[1], since[2])


async def _open(session: AsyncSession, vehicle: Vehicle, fix: Fix) -> int:
    gf = await find_geofence(session, fix.latitude, fix.longitude, owner_id=vehicle.owner_id)
    drive = Drive(vin=vehicle.vin, start_time=fix.timestamp, start_lat=fix.latitude, start_lon=fix.longitude,
                  # a zone names the place, as in the trips built from the cloud: nothing is asked outside
                  start_address=gf.name if gf else await reverse_geocode(fix.latitude, fix.longitude),
                  start_geofence_id=gf.id if gf else None,
                  distance_km=0.0, duration_seconds=0)
    session.add(drive)
    await session.flush()
    session.add(_position(drive.id, fix))
    _mem(vehicle.vin).open_drive = drive.id
    _mem(vehicle.vin).still_since = None
    _LOGGER.info("Traccar: trip started for %s [Drive #%s]", vehicle.vin[-6:], drive.id)
    return drive.id


async def _close(session: AsyncSession, vehicle: Vehicle, drive_id: int, end_time: datetime.datetime, lat: float, lon: float) -> None:
    vin = vehicle.vin
    _mem(vin).open_drive = None
    _mem(vin).still_since = None
    drive = await session.get(Drive, drive_id)
    if drive is None:
        return
    await session.flush()
    points = (await session.execute(
        select(DrivePosition).where(DrivePosition.drive_id == drive_id, DrivePosition.timestamp <= end_time).order_by(DrivePosition.timestamp))).scalars().all()
    # the distance from the stored fixes, which keep the accuracy and the motion flag the track points do not (calculations audit A20)
    fixes = (await session.execute(
        select(GpsPosition).where(GpsPosition.vin == vin, GpsPosition.timestamp >= drive.start_time, GpsPosition.timestamp <= end_time)
        .order_by(GpsPosition.timestamp))).scalars().all()
    meters = track_meters(fixes)
    if meters < MIN_DRIVE_M:
        for p in (await session.execute(select(DrivePosition).where(DrivePosition.drive_id == drive_id))).scalars():
            await session.delete(p)
        await session.delete(drive)
        _LOGGER.info("Traccar: trip of %s discarded (%.0f m)", vin[-6:], meters)
        return
    drive.end_time = end_time
    drive.end_lat, drive.end_lon = lat, lon
    gf = await find_geofence(session, lat, lon, owner_id=vehicle.owner_id)
    drive.end_address = gf.name if gf else await reverse_geocode(lat, lon)
    drive.end_geofence_id = gf.id if gf else None
    drive.distance_km = round(meters / 1000.0, 2)
    drive.duration_seconds = int((end_time - drive.start_time).total_seconds())
    speeds = [p.speed_kmh for p in points if p.speed_kmh]
    drive.speed_max_kmh = round(max(speeds), 1) if speeds else 0.0
    hours = drive.duration_seconds / 3600.0
    drive.speed_avg_kmh = round(drive.distance_km / hours, 1) if hours > 0 else 0.0
    _LOGGER.info("Traccar: trip closed for %s [Drive #%s] %.1f km", vin[-6:], drive_id, drive.distance_km)


async def close_silent_drives(session: AsyncSession, now: Optional[datetime.datetime] = None) -> int:
    """Closes the GPS-built drives whose tracker went silent (asleep after parking) for longer than `stop_minutes`.

    The end is the first fix of the final stop: walking back from the last fix while the points stay within `STOP_RADIUS_M`
    of it and below `MOVING_KMH` (a «motion» flag from GPS jitter at walking pace does not split the stop). If the car was still moving at the last fix (signal lost on the road) it ends at that last fix. Returns how many
    drives it closed."""
    now = now or utcnow()
    rows = (await session.execute(
        select(TraccarLink, Vehicle).join(Vehicle, Vehicle.vin == TraccarLink.vin)
        .where(TraccarLink.enabled.is_(True), TraccarLink.build_trips.is_(True)))).all()
    closed = 0
    for link, vehicle in rows:
        open_id = await _open_drive_id(session, vehicle.vin)
        if open_id is None:
            continue
        points = (await session.execute(
            select(DrivePosition).where(DrivePosition.drive_id == open_id).order_by(DrivePosition.timestamp.desc()).limit(500))).scalars().all()
        if not points:
            continue
        last = points[0]
        seen = max(last.timestamp, link.last_position_at or last.timestamp)
        if now - seen <= datetime.timedelta(minutes=max(1, link.stop_minutes or 5)):
            continue
        end = last
        if (last.speed_kmh or 0.0) <= MOVING_KMH:
            for p in points[1:]:
                if (p.speed_kmh or 0.0) > MOVING_KMH or haversine_distance_meters(p.latitude, p.longitude, last.latitude, last.longitude) > STOP_RADIUS_M:
                    break
                end = p
        await _close(session, vehicle, open_id, end.timestamp, last.latitude, last.longitude)
        await session.commit()
        closed += 1
    return closed
