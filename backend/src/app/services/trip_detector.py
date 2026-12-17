"""Trip detector and manager: a trip opens when the car leaves its parking spot and closes when it rests again."""
from __future__ import annotations

import datetime
import json
import logging
from typing import Any, Dict, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChargingSession, Drive, DrivePosition, Refuel, TelemetrySnapshot, Vehicle
from app.services import vehicle_runtime
from app.services.geofence import (
    find_geofence,
    haversine_distance_meters,
    reverse_geocode,
)
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

# A reading whose car clock has not moved for this long is the cloud repeating the car's last data (see `TripState.car_clock`)
STALE_DATA_MINUTES = 10
# A trip closed on such data goes on if the car moves again this soon with no parked reading in between (`TripState.stale_closed`)
REOPEN_AFTER_STALE_MINUTES = 60
# ...and only if the odometer went up over that gap at least this fast on average: it was driving without coverage. An underground
# car park has no coverage either, and a short errand there (40 min, 0.4 km of ramps) merged the trips there and back (data review
# of 01-12-2026, D3). An errand moves the whole-km odometer by 1 km at most: 6 km/h over the shortest gap that can close a trip on
# stale data (10 min); city driving, lights included, averages 15-25 km/h and the motorway case of 14-11-2026 was 50 km/h (20 km
# in 24 min). 15 km/h keeps both sides apart; a jam without coverage slower than that becomes two trips, each with its own km.
REOPEN_MIN_SPEED_KMH = 15.0


def _mem(vin: str) -> vehicle_runtime.TripState:
    """What this module remembers about the car between readings (its open trip, its last motion and idle reading, the marks of
    stale data): its section of the car's memory (services/vehicle_runtime.py)."""
    return vehicle_runtime.of(vin).trip
# Minutes stopped before a trip counts as finished
IDLE_MINUTES_TO_END_TRIP = 5
# With the car still switched on (high voltage), a stop of up to this long is part of the trip: a jam, a queue, waiting in double
# parking. On the owner's server (28-11-2026), 23 of 708 trips were one drive cut in two by such a stop, the car never off in the
# gap. A car left running longer than this (climate on, waiting) still ends its trip (calculations audit A11).
IDLE_MINUTES_TO_END_TRIP_CAR_ON = 30
# A trip left open across a restart is only resumed if there was activity less than this ago
RESUME_MAX_AGE = datetime.timedelta(minutes=30)
# An open trip that cannot be resumed is closed from what was stored of it (`close_from_history`): its end is the last reading with
# real motion before a stop of HISTORY_STOP_MINUTES; only the readings of HISTORY_MAX_HOURS after its start are looked at.
HISTORY_STOP_MINUTES = 30
HISTORY_MAX_HOURS = 12

# Recovering the start of a trip detected late
ASSUMED_TRIP_SPEED_KMH = 35.0          # to estimate how long it had been moving from the km covered since the idle reading
BACKFILL_MAX_AGE = datetime.timedelta(hours=6)       # an older idle reading is no longer a valid starting point
BACKFILL_MAX_MINUTES = 90.0
# The battery and fuel a trip starts with come from the last stopped reading if it is this recent. Switching the car on (and
# the first minute of warming up) often takes a point before the first moving reading arrives: 80 % parked and ready, 79 % at
# the first reading in motion. That point belongs to the trip, not to the time the car spent parked.
START_LEVELS_MAX_AGE = datetime.timedelta(minutes=15)
START_LEVELS_MAX_GAP = datetime.timedelta(hours=6)       # older idle readings still count if nothing happened since (_same_stop)

# A «trip» shorter than this and without kilometres is noise (a parking manoeuvre, a single moving reading)
MIN_TRIP_SECONDS = 60
# A stopped reading with the odometer of the last trip's end but the car this far away means the cloud had given a stale position
# when the trip closed (04-11-2026: the morning's position for an hour): the end moves there. Only this long after the end.
RELOCATE_METERS = 250.0
RELOCATE_MAX_AGE = datetime.timedelta(hours=6)
# A trip EVbro did not see: the car is read off again with more km than at the last stopped reading and no trip in between (it
# slept between two hourly readings and its live channel was stopped; 16-11-2026: 4 km and 3 battery points more, same spot, with
# data the car had produced 72 minutes after parking). It is recorded as its own trip, marked `unseen`, never added to the
# previous one. Less than this is the odometer ticking (it counts whole km), and faster than this between the two readings is
# the reading that closed the last trip running behind, not a trip.
UNSEEN_MIN_KM = 2
# How long a trip that should close waits for a read with the realtime data (see the close in `process_snapshot`)
PARTIAL_READ_WAIT_MIN = 30
UNSEEN_MAX_SPEED_KMH = 110.0
# An unseen trip is dated at the car's own typical speed for trips of that length: the median average speed of its last complete
# trips (seen from start to end) of the same band of distance, with at least TYPICAL_SPEED_MIN_TRIPS of them; 35 km/h without that
# history (calculations audit A6). Bands in km: 0–5, 5–20, 20–60 and more than 60.
TYPICAL_SPEED_BANDS_KM = (0.0, 5.0, 20.0, 60.0)
TYPICAL_SPEED_MIN_TRIPS = 3
TYPICAL_SPEED_SAMPLE = 30
CAR_ON_STATES = ("driving", "ready")


def fuel_litres(start_pct: Optional[float], end_pct: Optional[float], tank_liters: Optional[float]) -> float:
    """Litres spent on a trip out of the tank % at the start and the end and the tank size (50 L when the sheet has none)."""
    if start_pct is None or end_pct is None:
        return 0.0
    return round(max(0.0, start_pct - end_pct) / 100.0 * (tank_liters or 50.0), 2)


def late_start_from_speeds(late: Dict, start_odometer: Optional[float]) -> Optional[datetime.datetime]:
    """The start of a trip detected already moving, from the speed of its own moving readings: the km before the detection at
    that speed. 35 km/h put a motorway trip's start 35 min early (calculations A6). None with fewer than three readings or no
    km before the detection; never earlier than the idle reading."""
    speeds = late.get("speeds") or []
    if len(speeds) < 3 or start_odometer is None or late["odometer"] <= start_odometer:
        return None
    mean = sum(speeds) / len(speeds)
    if mean < 10.0:
        return None
    hours = (late["odometer"] - start_odometer) / mean
    return max(late["idle_at"], late["at"] - datetime.timedelta(hours=hours))


async def typical_speed_kmh(session: AsyncSession, vin: str, km: float) -> float:
    """The car's median average speed over its last complete trips of the same band of distance as `km` (see
    TYPICAL_SPEED_BANDS_KM), or ASSUMED_TRIP_SPEED_KMH with fewer than TYPICAL_SPEED_MIN_TRIPS of them. Trips with an estimated
    start (seen late or unseen) do not count: their speed is itself an estimate. Example: 9 km with past 5–20 km trips at 30, 45
    and 60 km/h → 45 km/h (12 min of driving, not the 15.4 of 35 km/h)."""
    low = max(b for b in TYPICAL_SPEED_BANDS_KM if b <= km)
    higher = [b for b in TYPICAL_SPEED_BANDS_KM if b > low]
    query = select(Drive.speed_avg_kmh).where(
        Drive.vin == vin, Drive.end_time.is_not(None), Drive.unseen.isnot(True), Drive.start_estimated.isnot(True),
        Drive.distance_km >= low, Drive.speed_avg_kmh > 0)
    if higher:
        query = query.where(Drive.distance_km < higher[0])
    speeds = sorted((await session.execute(query.order_by(Drive.start_time.desc()).limit(TYPICAL_SPEED_SAMPLE))).scalars())
    if len(speeds) < TYPICAL_SPEED_MIN_TRIPS:
        return ASSUMED_TRIP_SPEED_KMH
    middle = len(speeds) // 2
    return speeds[middle] if len(speeds) % 2 else (speeds[middle - 1] + speeds[middle]) / 2.0


def output_power_kw(telemetry: Dict[str, Any]) -> Optional[float]:
    """What the battery is giving out, in kW, or None when it is not giving (calculations audit E23). The car reports the high-voltage
    current with its sign: positive while it drives the car, negative while it charges, by cable, braking or with the petrol engine
    (on the owner's server in November 2026, 9,123 of 9,129 readings while charging were negative, and most of those at speed
    positive). `charge_power_kw` is no use here: the core takes its absolute value, so braking would count as power."""
    voltage, current = telemetry.get("battery_voltage"), telemetry.get("battery_current")
    if voltage is None or current is None or current <= 0 or voltage <= 0:
        return None
    return round(voltage * current / 1000.0, 1)


def engine_reported(raw: Any) -> Optional[bool]:
    """Whether a reading's raw payload says the petrol engine is running (`engineState`); None when it does not say. Unlike
    `engine_running`, a battery charging with no cable does not count: braking does that too, and a trip's chart marks the engine
    minute by minute (docs/trips.md, «Gráfica del viaje»)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict) or raw.get("engineState") in (None, ""):
        return None
    return str(raw.get("engineState")).strip() in ("1", "1.0")


def engine_running(telemetry: Dict) -> bool:
    """Whether this reading shows the petrol engine on: `engineState`, or the battery charging with no cable (the engine charging it)."""
    return telemetry.get("engine_state") is True or (telemetry.get("is_charging") is True and telemetry.get("cable_connected") is False)


ENGINE_EV_GAP_KM = 2.0       # the EV odometer moved this much less than the total one: part of the trip was on petrol (A5)


def forget_petrol(drive: Drive) -> None:
    """A trip of an electric car (no tank, `Vehicle.has_tank`) keeps no tank level, litres nor petrol engine (08-12-2026): a stray
    fuel level from its cloud, or a «charging without a cable» reading while braking, would have counted it as driven with petrol
    and taken it out of the electric consumption (`stats.electric_only`). Applied when a trip closes and when an unseen one is built."""
    drive.start_fuel = drive.end_fuel = drive.fuel_used_l = None
    drive.fuel_refuelled_pct = 0.0
    drive.engine_seen = None


def engine_by_ev_odometer(distance_km: Optional[float], start_ev: Optional[float], end_ev: Optional[float]) -> bool:
    """Whether the car's two odometers say the engine ran on a trip: the EV one (it only counts km with the engine off) moved
    `ENGINE_EV_GAP_KM` or more less than the trip's km. Both count whole km a little out of phase, so one km less is noise. An EV
    reading that went back is a bad reading and says nothing. Used when a trip closes and when an unseen one is built (until
    05-12-2026 the unseen ones skipped it: 14 trips of 90 days counted as electric with most of their km on petrol)."""
    if distance_km is None or start_ev is None or end_ev is None or end_ev < start_ev:
        return False
    return distance_km - (end_ev - start_ev) >= ENGINE_EV_GAP_KM


def signed_fuel_litres(drive, tank_liters: Optional[float]) -> float:
    """A trip's litres for adding up a period: the tank points it really went down, a rise included (the gauge wobbles a point
    either way). Each trip on its own keeps `fuel_used_l` (never below 0), but summed that way the wobble only ever added: a month
    of electric trips gained phantom litres (calculations audit A10). The period total is then kept at 0 or more."""
    if drive.start_fuel is None or drive.end_fuel is None:
        return drive.fuel_used_l or 0.0
    return (drive.start_fuel + (drive.fuel_refuelled_pct or 0.0) - drive.end_fuel) / 100.0 * (tank_liters or 50.0)


REFUEL_WINDOW = datetime.timedelta(days=1)          # refuels looked at around a trip
CLOSE_SLACK = datetime.timedelta(minutes=10)         # a trip closes some minutes after its last reading


def refuel_in_trip(drive, refuel, end: datetime.datetime) -> bool:
    """Whether a refuel's tank points belong to a trip (`end`: when the trip closed, or its last reading).

    By odometer when both sides have one (the refuel form keeps the day but not the hour, so the time alone can place a refuel in
    the wrong trip): strictly between the trip's first and last odometer (whole km) it is the trip's. At its first odometer it is
    the trip's when the trip started with the level before the refuel (the car was read at the pump before filling and then drove
    off), at its last one when the trip ended with the level after it (the trip's last reading came after the pump). Without the
    trip's level there, or without odometers, by time.

    Before 05-12-2026 those two odometers went by time alone, and a refuel recorded a minute before the start, or after the trip had
    closed, was left out: the tank's rise came out as negative litres, which cancelled real ones in every period sum (9 trips in 30
    days on the owner's server; a car with 772 km driven with the engine showed 0 l/100 km). Migration 0058 fixed the past ones."""
    in_time = drive.start_time <= refuel.timestamp <= end
    if refuel.odometer is None or drive.start_odometer is None or drive.end_odometer is None:
        return in_time
    at, first, last = int(refuel.odometer), int(drive.start_odometer), int(drive.end_odometer)
    if first < at < last:
        return True
    before, after = refuel.fuel_before_pct, refuel.fuel_after_pct
    votes = []
    if at == first and drive.start_fuel is not None:
        votes.append(abs(drive.start_fuel - before) < abs(drive.start_fuel - after))
    if at == last and drive.end_fuel is not None:
        votes.append(abs(drive.end_fuel - after) < abs(drive.end_fuel - before))
    if votes:
        return any(votes)
    return at in (first, last) and in_time


async def reattribute_refuels(session: AsyncSession, vin: str, around: datetime.datetime) -> int:
    """Works the refuelled points (and so the litres) out again for the closed trips around a refuel that has just been recorded,
    settled, edited or deleted: it may belong to a trip that had already closed (its last reading came after the pump, and the
    refuel detector only saw the rise at the next stop). Returns how many trips changed."""
    tank = (await session.execute(select(Vehicle.fuel_tank_liters).where(Vehicle.vin == vin))).scalar_one_or_none()
    drives = (await session.execute(select(Drive).where(
        Drive.vin == vin, Drive.end_time.is_not(None), Drive.start_fuel.is_not(None), Drive.end_fuel.is_not(None),
        Drive.start_time >= around - 2 * REFUEL_WINDOW, Drive.start_time <= around + REFUEL_WINDOW))).scalars().all()
    changed = 0
    for d in drives:
        points = await TripDetector._refuelled_during(session, d, d.end_time + CLOSE_SLACK)
        if points != round(d.fuel_refuelled_pct or 0.0, 1):
            d.fuel_refuelled_pct = points
            d.fuel_used_l = fuel_litres(d.start_fuel + points, d.end_fuel, tank)
            changed += 1
    return changed


def resolve_distance(start_odometer: Optional[float], end_odometer: Optional[float]) -> Optional[float]:
    """Distance of a drive: the odometer alone, in whole kilometres, never negative.

    The GPS track is deliberately left out. The car's odometer only shows whole kilometres, so adding the GPS decimals on top
    (as earlier versions did) counted them twice: the next drive's odometer step already included them, and sums of drives
    drifted above the car's own total. The track is kept for the map, the replay and the geofences, where a coverage gap is
    visible instead of silently wrong. Short hops may read 0 km, exactly as on the dashboard."""
    if start_odometer is None or end_odometer is None:
        return None
    return float(max(0, int(end_odometer) - int(start_odometer)))


class TripDetector:
    @staticmethod
    def has_open_trip(vin: str) -> bool:
        """True while a trip is open: the poller shortens its interval so it can close it after 5 min stopped."""
        return vehicle_runtime.peek(vin).trip.active_drive is not None

    @classmethod
    async def _resume_open_drive(cls, session: AsyncSession, vin: str, now: datetime.datetime) -> Optional[int]:
        """After a restart: resumes this car's open trip if there was recent activity. The others are closed from what was stored
        of them: an open trip that is not resumed used to stay open for ever (29-11-2026: 17 on the server, the oldest from 16-11,
        and up to four on one car — one per restart that caught a trip under way)."""
        open_drives = (await session.execute(
            select(Drive).where(Drive.vin == vin, Drive.end_time.is_(None)).order_by(Drive.start_time.desc())
        )).scalars().all()
        if not open_drives:
            return None
        drive, older = open_drives[0], open_drives[1:]
        vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
        if vehicle is not None:
            for stale in older:
                await cls.close_from_history(session, vehicle, stale, now)
        last = (await session.execute(
            select(DrivePosition).where(DrivePosition.drive_id == drive.id).order_by(DrivePosition.timestamp.desc()).limit(1)
        )).scalar_one_or_none()
        last_at = last.timestamp if last else drive.start_time
        if now - last_at > RESUME_MAX_AGE:
            if vehicle is not None:
                await cls.close_from_history(session, vehicle, drive, now)
            return None
        _mem(vin).active_drive = drive.id
        _mem(vin).last_motion_at = last_at
        _LOGGER.info(f"Open trip resumed after a restart for {vin[-6:]} [Drive #{drive.id}]")
        return drive.id

    @classmethod
    async def _same_stop(cls, session: AsyncSession, vin: str, idle: Dict, now: datetime.datetime, odometer, battery) -> bool:
        """Whether the last idle reading, older than START_LEVELS_MAX_AGE, still gives the battery and tank the trip left with: up to
        START_LEVELS_MAX_GAP old, the odometer moved 1 km at most, the battery fell 2 points at most and nothing was charged in
        between. A parked car is read hourly, so the 15-minute rule missed three departures in four and the point lost on
        switching on went to «idle drain» instead of the trip (calculations audit A4). A bigger fall stays with the parked time
        (remote climate, for example)."""
        if now - idle["time"] > START_LEVELS_MAX_GAP or idle.get("battery") is None or battery is None:
            return False
        if idle.get("odometer") is None or odometer is None or odometer - idle["odometer"] > 1.0:
            return False
        if not 0 <= idle["battery"] - battery <= 2.0:
            return False
        charged = (await session.execute(select(func.count()).select_from(ChargingSession).where(
            ChargingSession.vin == vin, ChargingSession.start_time > idle["time"], ChargingSession.start_time <= now))).scalar()
        return not charged

    @classmethod
    async def _previous_idle(cls, session: AsyncSession, vin: str, now: datetime.datetime) -> Optional[Dict]:
        """Last idle reading before this one: from memory or, after a restart, from the database."""
        prev = _mem(vin).last_idle
        if prev is not None:
            return prev
        stmt = (
            select(TelemetrySnapshot)
            .where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp < now - datetime.timedelta(seconds=1))
            .order_by(TelemetrySnapshot.timestamp.desc())
            .limit(5)
        )
        for row in (await session.execute(stmt)).scalars():
            if (row.speed_kmh or 0.0) <= 2.0:
                return {"time": row.timestamp, "lat": row.latitude, "lon": row.longitude, "odometer": row.odometer_km,
                        "battery": row.battery_level, "fuel": row.fuel_level, "ev_odometer": _raw_ev_odometer(row.raw_data)}
        return None

    @staticmethod
    def _backfill(prev: Optional[Dict], now: datetime.datetime, odometer: Optional[float]) -> Optional[Dict]:
        """Estimated start of a trip detected with the car already moving, or None when there is no reliable base.

        It needs a recent idle reading and the odometer to have moved since then (otherwise the trip started just now). The time is
        estimated from the km covered, never earlier than the idle reading. The reading's position, when it has one, is the start."""
        if not prev:
            return None
        if odometer is None or prev.get("odometer") is None or odometer <= prev["odometer"]:
            return None
        if now - prev["time"] > BACKFILL_MAX_AGE:
            return None
        minutes = min(BACKFILL_MAX_MINUTES, (odometer - prev["odometer"]) / ASSUMED_TRIP_SPEED_KMH * 60.0)
        return {**prev, "start_time": max(prev["time"], now - datetime.timedelta(minutes=minutes))}

    @classmethod
    async def _refuelled_during(cls, session: AsyncSession, drive: Drive, now: datetime.datetime) -> float:
        """Tank points put in by the refuels of this trip (`refuel_in_trip`); `now` is when it closed."""
        rows = (await session.execute(
            select(Refuel).where(Refuel.vin == drive.vin, Refuel.fuel_before_pct.is_not(None), Refuel.fuel_after_pct.is_not(None),
                                 Refuel.timestamp >= drive.start_time - REFUEL_WINDOW, Refuel.timestamp <= now + REFUEL_WINDOW)
        )).scalars().all()
        return round(sum(max(0.0, r.fuel_after_pct - r.fuel_before_pct) for r in rows if refuel_in_trip(drive, r, now)), 1)

    @classmethod
    async def process_snapshot(
        cls,
        session: AsyncSession,
        vehicle: Vehicle,
        telemetry: Dict,
    ) -> Optional[Drive]:
        """Processes a telemetry snapshot and manages the trip's life cycle."""
        vin = vehicle.vin
        now = utcnow()
        speed = telemetry.get("speed_kmh", 0.0) or 0.0
        lat = telemetry.get("latitude")
        lon = telemetry.get("longitude")
        alt = telemetry.get("altitude")
        heading = telemetry.get("heading")
        battery = telemetry.get("battery_level")
        odometer = telemetry.get("odometer_km")

        active_drive_id = _mem(vin).active_drive
        if active_drive_id is None and _mem(vin).last_idle is None:
            active_drive_id = await cls._resume_open_drive(session, vin, now)
        is_moving = speed > 2.0 or telemetry.get("state") == "driving"
        repeated, stale = _repeated_data(vin, telemetry.get("raw_data"), now)
        if repeated:
            is_moving = False                                     # the cloud repeating the car's last data: no news of motion
        elif not is_moving:
            _mem(vin).stale_closed = None                         # fresh data of a car standing still: it had parked
        # Stop-and-go in a jam: a reading can catch the car standing although it moved since the last one; with the car still ON, an
        # odometer that went up keeps an open trip alive. Not with the car off or unknown: that is the end of a trip, and keeping it open
        # one more reading kept the poller at its trip pace (more calls to the cloud). It never starts a trip either.
        previous_odometer = _mem(vin).last_odometer
        if odometer is not None:
            _mem(vin).last_odometer = odometer
        moved_by_odometer = (active_drive_id is not None and not repeated and telemetry.get("high_voltage_on") is True and odometer is not None
                             and previous_odometer is not None and odometer > previous_odometer)

        if is_moving or moved_by_odometer:
            _mem(vin).last_motion_at = now
        cable = bool(telemetry.get("cable_connected"))
        if not cable:
            _mem(vin).stale_cable = False
        elif is_moving:
            _mem(vin).stale_cable = True                          # a moving car cannot be plugged in (see `TripState.stale_cable`)
        # High voltage: the first reading with it off sets the end time; switching it back on discards it
        hv = telemetry.get("high_voltage_on")
        if hv is False and not is_moving:
            if _mem(vin).hv_off_at is None:
                _mem(vin).hv_off_at = now
        else:
            _mem(vin).hv_off_at = None

        # 1. Check whether a new trip must start. A position is not required: some cars never get one from the cloud (two S800,
        # 08-11-2026) and their trips are still measured by the odometer, the battery and the tank; they just have no route or address
        if active_drive_id is None and is_moving:
            active_drive_id = await cls._reopen_after_coverage(session, vin, now, odometer)
        if active_drive_id is None and is_moving:
            # If the trip is detected late (the reading arrives with the car already moving), it starts at the last idle reading
            idle = await cls._previous_idle(session, vin, now)
            back = cls._backfill(idle, now, odometer)
            s_lat, s_lon = (back["lat"], back["lon"]) if back else (lat, lon)
            if s_lat is None or s_lon is None:
                s_lat, s_lon = lat, lon
            # Levels at departure: the recovered start, or the stopped reading just before (car switched on, then moving)
            levels = back or (idle if idle and (now - idle["time"] <= START_LEVELS_MAX_AGE
                                                or await cls._same_stop(session, vin, idle, now, odometer, battery)) else None)
            start_battery = levels["battery"] if levels and levels.get("battery") is not None else battery
            start_fuel = levels["fuel"] if levels and levels.get("fuel") is not None else telemetry.get("fuel_level")
            # Electric-only odometer: from the same reading as the total odometer, or the two would not match
            start_ev = back.get("ev_odometer") if back else telemetry.get("ev_odometer_km")

            # Look up whether it is inside a geofence (with a position only)
            gf, addr = None, None
            if s_lat is not None and s_lon is not None:
                gf = await find_geofence(session, s_lat, s_lon, owner_id=vehicle.owner_id)
                addr = gf.name if gf else await reverse_geocode(s_lat, s_lon)

            temp = telemetry.get("outside_temp")
            climate = telemetry.get("climate_on", False)

            new_drive = Drive(
                vin=vin,
                start_time=back["start_time"] if back else now,
                start_lat=s_lat,
                start_lon=s_lon,
                start_address=addr,
                start_geofence_id=gf.id if gf else None,
                start_odometer=back["odometer"] if back else odometer,
                start_ev_odometer=start_ev,
                start_battery_pct=start_battery,
                start_fuel=start_fuel,
                start_estimated=bool(back),
                outside_temp_avg=temp,
                climate_used=climate,
                speed_max_kmh=speed,
                speed_avg_kmh=speed,
                engine_seen=engine_running(telemetry),
                max_power_kw=output_power_kw(telemetry) or 0.0,
            )
            session.add(new_drive)
            await session.flush()
            if back and s_lat is not None and s_lon is not None:
                # The track starts at the starting point, not halfway
                session.add(DrivePosition(drive_id=new_drive.id, timestamp=new_drive.start_time, latitude=s_lat, longitude=s_lon,
                                          speed_kmh=0.0, battery_pct=back["battery"]))

            active_drive_id = new_drive.id
            _mem(vin).active_drive = active_drive_id
            _mem(vin).valid = {"drive": active_drive_id}
            if back and odometer is not None:
                _mem(vin).late_start = {"drive": active_drive_id, "at": now, "odometer": odometer, "idle_at": back["time"], "speeds": []}
            _LOGGER.info(f"New trip started for {vin[-6:]} [Drive #{active_drive_id}]" + (" (estimated start)" if back else ""))

        # 2. With an active trip, record the point and check whether it ends
        if active_drive_id is not None:
            drive = await session.get(Drive, active_drive_id)
            if not drive:
                _mem(vin).active_drive = None
                return None

            # Add a position when the coordinates are valid
            if lat is not None and lon is not None:
                pos = DrivePosition(
                    drive_id=active_drive_id,
                    timestamp=now,
                    latitude=lat,
                    longitude=lon,
                    altitude=alt,
                    heading=heading,
                    speed_kmh=speed,
                    battery_pct=battery,
                    fuel_pct=telemetry.get("fuel_level"),
                    engine_on=engine_reported(telemetry.get("raw_data")),
                )
                session.add(pos)

            valid = _mem(vin).valid
            if valid is None or valid["drive"] != drive.id:
                valid = _mem(vin).valid = {"drive": drive.id}
            for key, value in (("odometer", odometer), ("ev_odometer", telemetry.get("ev_odometer_km")), ("battery", battery),
                               ("fuel", telemetry.get("fuel_level"))):
                if value is not None:
                    valid[key] = value

            late = _mem(vin).late_start
            if late and late["drive"] == drive.id and speed >= 5.0:
                late["speeds"].append(speed)
            if engine_running(telemetry):
                drive.engine_seen = True
            # Top speed from every reading, with or without a position: cars without GPS kept their first reading's (calculations E7)
            if speed > (drive.speed_max_kmh or 0.0):
                drive.speed_max_kmh = round(speed, 1)
            power = output_power_kw(telemetry)
            if power is not None and power > (drive.max_power_kw or 0.0):
                drive.max_power_kw = power

            # 3. Check the end-of-trip condition (stopped for more than IDLE_MINUTES_TO_END_TRIP)
            last_motion = _mem(vin).last_motion_at or drive.start_time
            stopped_duration = (now - last_motion).total_seconds() / 60.0

            # Also end it when the car gets plugged in (a charge from the grid). `is_charging` alone is not enough: the combustion
            # engine charges the battery on the road and the car reports that as charging (04-11-2026: one trip cut into five)
            # A cable already reported while the car was moving is stale: the trip then ends by the minutes stopped
            force_end = cable and not _mem(vin).stale_cable

            # A read that came without the realtime data (no odometer or no battery: the cloud answered only the position, or only
            # part of it) does not close the trip: closing on it lost the km or the kWh for good (calculations audit E4). The next full
            # read closes it; if none comes within PARTIAL_READ_WAIT_MIN more minutes, it closes anyway with the last valid values
            # seen during the trip (`TripState.valid`), not with an empty end.
            partial = odometer is None or battery is None
            # Stopped with the car still on: a longer wait before closing (IDLE_MINUTES_TO_END_TRIP_CAR_ON); off or unknown, as before
            idle_limit = IDLE_MINUTES_TO_END_TRIP_CAR_ON if telemetry.get("high_voltage_on") is True else IDLE_MINUTES_TO_END_TRIP
            if stale:
                idle_limit = IDLE_MINUTES_TO_END_TRIP             # «on» is the car's last word before it lost coverage, not news
            if partial and not force_end and stopped_duration < idle_limit + PARTIAL_READ_WAIT_MIN:
                return None
            if stopped_duration >= idle_limit or force_end:
                # Close the trip
                hv_off = _mem(vin).hv_off_at
                if stopped_duration >= idle_limit:
                    # The trip ends when the car was switched off (if seen), never before the last motion
                    drive.end_time = hv_off if hv_off and last_motion <= hv_off <= now else last_motion
                else:
                    drive.end_time = now
                drive.end_lat = lat
                drive.end_lon = lon
                # what this read lacks, from the last reading of the trip that had it (calculations audit E4)
                end_levels = {"odometer": odometer, "ev_odometer": telemetry.get("ev_odometer_km"), "battery": battery,
                              "fuel": telemetry.get("fuel_level")}
                valid = _mem(vin).valid or {}
                _mem(vin).valid = None
                if valid.get("drive") == drive.id:
                    end_levels = {key: value if value is not None else valid.get(key) for key, value in end_levels.items()}
                odometer, battery = end_levels["odometer"], end_levels["battery"]
                telemetry = {**telemetry, "ev_odometer_km": end_levels["ev_odometer"], "fuel_level": end_levels["fuel"]}
                late_start = _mem(vin).late_start
                _mem(vin).late_start = None
                distance = await cls._apply_end(session, vehicle, drive, lat, lon, end_levels, now, late_start)

                if drive.duration_seconds < MIN_TRIP_SECONDS and not (distance and distance > 0):
                    # Noise: a manoeuvre or a single moving reading, without kilometres. Not a trip.
                    _LOGGER.info(f"Discarded a {drive.duration_seconds} s trip without kilometres for {vin[-6:]} [Drive #{drive.id}]")
                    await session.flush()      # (this reading's point was not saved yet: save it and delete it with the rest)
                    await session.execute(delete(DrivePosition).where(DrivePosition.drive_id == drive.id))
                    await session.delete(drive)
                    await session.flush()
                    _end_trip_memory(vin)
                    _remember_idle(vin, now, lat, lon, odometer, battery, telemetry, is_moving)
                    return None

                await session.flush()
                _LOGGER.info(
                    f"Trip completed for {vin[-6:]} [Drive #{drive.id}]: "
                    f"{drive.distance_km} km in {drive.duration_seconds // 60} min."
                )
                _end_trip_memory(vin)
                if stale:
                    _mem(vin).stale_closed = {"id": drive.id, "at": drive.end_time, "odometer": drive.end_odometer}
                _mem(vin).last_closed = {"id": drive.id, "end_time": now, "odometer": odometer, "lat": lat, "lon": lon}
                _remember_idle(vin, now, lat, lon, odometer, battery, telemetry, is_moving)
                return drive

        if not is_moving and active_drive_id is None:
            # Only with no trip under way and with the car OFF, on a fresh reading or on a repeated one that says «off» (a parked
            # car's position refreshed by the cloud comes with its frozen data; see RELOCATE_METERS). Never with the car on: a
            # reading repeated at the start of the next trip, or the first fresh one catching the car standing at a traffic light
            # or its garage door (`ready`, odometer still on the same whole km), moved the previous trip's end onto the road
            # (data review of 01-12-2026, D2, and the audit of the same day, N1). A car left on at its destination moves the end
            # with its first reading off.
            car_on = telemetry.get("state") in CAR_ON_STATES
            if not car_on and (not repeated or telemetry.get("high_voltage_on") is False):
                await cls._relocate_last_end(session, vehicle, now, lat, lon, odometer)
            await cls._record_unseen_drive(session, vehicle, now, telemetry)
        # Not the «last idle reading»: a repeated reading during a trip, which is not the car standing still (D2), and a car that
        # is on and standing somewhere else with the same odometer, which has set off (N1)
        not_idle = (is_moving or (repeated and active_drive_id is not None)
                    or _on_away_from_last_idle(vin, telemetry, lat, lon, odometer)
                    or (active_drive_id is None and _on_with_more_km_than_last_idle(vin, telemetry, odometer)))
        _remember_idle(vin, now, lat, lon, odometer, battery, telemetry, not_idle)
        return None

    @classmethod
    async def _reopen_after_coverage(cls, session: AsyncSession, vin: str, now: datetime.datetime,
                                     odometer: Optional[float]) -> Optional[int]:
        """The trip closed for stale data goes on when the car moves again soon, with no parked reading in between, and its
        odometer says it kept driving over the gap (REOPEN_MIN_SPEED_KMH; see `TripState.stale_closed`). Returns its id, or None
        to start a new trip (also when either odometer is unknown: two trips keep the stop visible)."""
        closed = _mem(vin).stale_closed
        _mem(vin).stale_closed = None
        if closed is None or now - closed["at"] > datetime.timedelta(minutes=REOPEN_AFTER_STALE_MINUTES):
            return None
        hours = max((now - closed["at"]).total_seconds(), 1.0) / 3600.0
        if odometer is None or closed.get("odometer") is None or (odometer - closed["odometer"]) / hours < REOPEN_MIN_SPEED_KMH:
            _LOGGER.info(f"Trip of {vin[-6:]} not reopened after a stretch without coverage: the odometer barely moved (a stop)")
            return None
        drive = await session.get(Drive, closed["id"])
        if drive is None:
            return None
        drive.end_time = None
        _mem(vin).last_closed = None
        _mem(vin).active_drive = drive.id
        _mem(vin).last_motion_at = now
        _LOGGER.info(f"Trip of {vin[-6:]} goes on after a stretch without coverage [Drive #{drive.id}]")
        return drive.id

    @classmethod
    async def close_from_history(cls, session: AsyncSession, vehicle: Vehicle, drive: Drive,
                                 now: Optional[datetime.datetime] = None) -> Optional[Drive]:
        """Closes an open trip with what EVbro stored of it, for a trip that can no longer close on its own (left open by a restart,
        or by data that stopped coming) and for «Cerrar» in Viajes. The end is the last reading with real motion — speed or the car
        «driving», with the car's own clock moving — before a stop of HISTORY_STOP_MINUTES; the levels and the place, those of the
        first reading after it that has them (the car parked), else the last that had them. A trip that ends up shorter than
        MIN_TRIP_SECONDS (or without any reading in motion) and without km is deleted, as on a normal close. Returns the closed trip, or None when it was deleted."""
        now = now or utcnow()
        vin = vehicle.vin
        until = min(now, drive.start_time + datetime.timedelta(hours=HISTORY_MAX_HOURS))
        next_start = (await session.execute(select(func.min(Drive.start_time)).where(
            Drive.vin == vin, Drive.id != drive.id, Drive.start_time > drive.start_time))).scalar()
        if next_start is not None:
            until = min(until, next_start - datetime.timedelta(seconds=1))   # never into the car's next trip
        rows = (await session.execute(
            select(TelemetrySnapshot).where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp >= drive.start_time,
                                            TelemetrySnapshot.timestamp <= until).order_by(TelemetrySnapshot.timestamp)
        )).scalars().all()
        end_at, end_index, clock = drive.start_time, None, None
        for i, row in enumerate(rows):
            if end_index is not None and row.timestamp - end_at >= datetime.timedelta(minutes=HISTORY_STOP_MINUTES):
                break                                             # stopped long enough: the trip had ended
            row_clock = _car_clock(_as_dict(row.raw_data))
            repeated = row_clock is not None and row_clock == clock
            clock = row_clock if row_clock is not None else clock
            if not repeated and ((row.speed_kmh or 0.0) > 2.0 or row.state == "driving"):
                end_at, end_index = row.timestamp, i
        if end_index is None:
            # no reading in motion was stored: the trip's last GPS point, else the first reading that shows the car again (the
            # latest it can have ended), else its start
            last_point = (await session.execute(select(func.max(DrivePosition.timestamp)).where(
                DrivePosition.drive_id == drive.id))).scalar()
            seen = next((r.timestamp for r in rows if r.timestamp > drive.start_time and r.odometer_km is not None), None)
            if last_point is not None and last_point <= drive.start_time:
                last_point = None
            end_at = last_point or seen or drive.start_time
            after = [r for r in rows if r.timestamp >= end_at]
            before = [r for r in reversed(rows) if r.timestamp < end_at]
        else:
            after = rows[end_index + 1:]
            before = list(reversed(rows[:end_index + 1]))

        def first(attr):
            for row in [*after[:5], *before]:
                if getattr(row, attr) is not None:
                    return getattr(row, attr)
            return None

        def raw_ev(row):
            return _raw_ev_odometer(_as_dict(row.raw_data))

        ev = next((raw_ev(r) for r in [*after[:5], *before] if raw_ev(r) is not None), None)
        levels = {"odometer": first("odometer_km"), "ev_odometer": ev, "battery": first("battery_level"), "fuel": first("fuel_level")}
        place = next((r for r in [*after[:5], *before] if r.latitude is not None and r.longitude is not None), None)
        drive.end_time = max(end_at, drive.start_time)
        distance = await cls._apply_end(session, vehicle, drive, place.latitude if place else None, place.longitude if place else None,
                                        levels, now)
        if _mem(vin).active_drive == drive.id:                   # it was the trip under way: the detector starts afresh
            _end_trip_memory(vin)
            _mem(vin).valid = _mem(vin).late_start = None
        if (drive.duration_seconds < MIN_TRIP_SECONDS or (end_index is None and rows)) and not (distance and distance > 0):
            await session.execute(delete(DrivePosition).where(DrivePosition.drive_id == drive.id))
            await session.delete(drive)
            await session.flush()
            _LOGGER.info(f"Open trip without kilometres deleted for {vin[-6:]} [Drive #{drive.id}]")
            return None
        await session.flush()
        _LOGGER.info(f"Open trip closed from its stored readings for {vin[-6:]} [Drive #{drive.id}]: "
                     f"{drive.distance_km} km in {drive.duration_seconds // 60} min.")
        return drive

    @classmethod
    async def _apply_end(cls, session: AsyncSession, vehicle: Vehicle, drive: Drive, lat, lon, levels: Dict,
                         now: datetime.datetime, late: Optional[Dict] = None) -> Optional[float]:
        """Fills the end of a trip whose `end_time` is set: levels (odometer, EV odometer, battery, fuel), distance, duration,
        energy, litres, destination and average speed. Used when a trip closes on a reading and when one is closed from what was
        stored of it (`close_from_history`). Returns the distance from the odometer, if there is one."""
        drive.end_lat = lat
        drive.end_lon = lon
        drive.end_odometer = levels.get("odometer")
        drive.end_ev_odometer = levels.get("ev_odometer")
        drive.end_battery_pct = levels.get("battery")

        # Distance (odometer only) and duration
        distance = resolve_distance(drive.start_odometer, drive.end_odometer)
        if distance is not None:
            drive.distance_km = distance
        if engine_by_ev_odometer(drive.distance_km, drive.start_ev_odometer, drive.end_ev_odometer):
            drive.engine_seen = True          # the EV odometer moved 2 km less than the total: some km were on petrol (A5)

        if late and late["drive"] == drive.id:
            better = late_start_from_speeds(late, drive.start_odometer)
            if better is not None:
                drive.start_time = better
        drive.duration_seconds = max(0, int((drive.end_time - drive.start_time).total_seconds()))

        if drive.start_battery_pct is not None and drive.end_battery_pct is not None:
            drive.battery_used_pct = max(0.0, round(drive.start_battery_pct - drive.end_battery_pct, 1))
            drive.energy_consumed_kwh = round((drive.battery_used_pct / 100.0) * (vehicle.battery_capacity_kwh or 19.27), 2)

        # The car reports the tank as a % (`oilSurplus`), like the battery: the litres are the points spent times the
        # tank size of the vehicle sheet (until 0024 the points themselves were stored as litres: 57 % came out as 57 L)
        drive.end_fuel = levels.get("fuel")
        if drive.start_fuel is not None and drive.end_fuel is not None:
            # A pump stop on the way puts points in: the litres spent are those consumed before and after it
            drive.fuel_refuelled_pct = await cls._refuelled_during(session, drive, now)
            drive.fuel_used_l = fuel_litres(drive.start_fuel + drive.fuel_refuelled_pct, drive.end_fuel, vehicle.fuel_tank_liters)
        if not vehicle.has_tank:
            forget_petrol(drive)

        # Geocode the destination (with a position only)
        end_gf, end_addr = None, None
        if lat is not None and lon is not None:
            end_gf = await find_geofence(session, lat, lon, owner_id=vehicle.owner_id)
            end_addr = end_gf.name if end_gf else await reverse_geocode(lat, lon)
        drive.end_geofence_id = end_gf.id if end_gf else None
        drive.end_address = end_addr

        # Average speed
        if drive.duration_seconds > 0 and drive.distance_km > 0:
            hours = drive.duration_seconds / 3600.0
            drive.speed_avg_kmh = round(drive.distance_km / hours, 1)
        else:
            drive.speed_avg_kmh = 0.0          # no distance: not the instant speed of its first reading (calculations E20)
        return distance

    @classmethod
    async def _record_unseen_drive(cls, session: AsyncSession, vehicle: Vehicle, now: datetime.datetime, telemetry: Dict) -> Optional[Drive]:
        """The car is off and reads UNSEEN_MIN_KM or more than at the last stopped reading, with no trip in between: it drove
        while nobody was looking. Records that trip from the two readings (km, battery, fuel, where it was before and where
        it is now), with estimated times and no route, marked `unseen`."""
        vin = vehicle.vin
        odometer = telemetry.get("odometer_km")
        prev = await cls._previous_idle(session, vin, now)
        if (odometer is None or not prev or prev.get("odometer") is None or telemetry.get("high_voltage_on") is True
                or telemetry.get("state") in CAR_ON_STATES):
            return None                                          # still on: if it is driving, the trip starts with the next reading
        km = int(odometer) - int(prev["odometer"])
        hours = max((now - prev["time"]).total_seconds(), 1.0) / 3600.0
        if km < UNSEEN_MIN_KM or km / hours > UNSEEN_MAX_SPEED_KMH:
            return None
        # A trip already recorded since that reading (built from GPS fixes, or closed on this very reading) has those km
        known = (await session.execute(select(Drive.id).where(Drive.vin == vin, Drive.end_time.is_not(None),
                                                               Drive.end_time > prev["time"]).limit(1))).first()
        if known is not None:
            return None

        end_time = _car_clock(telemetry.get("raw_data"))          # when the car produced this data: closer to the arrival than `now`
        if end_time is None or not prev["time"] < end_time <= now:
            end_time = now
        start_time = max(prev["time"], end_time - datetime.timedelta(hours=km / await typical_speed_kmh(session, vin, km)))
        lat, lon = telemetry.get("latitude"), telemetry.get("longitude")
        s_lat, s_lon = prev.get("lat"), prev.get("lon")
        start_gf = await find_geofence(session, s_lat, s_lon, owner_id=vehicle.owner_id) if s_lat is not None and s_lon is not None else None
        end_gf = await find_geofence(session, lat, lon, owner_id=vehicle.owner_id) if lat is not None and lon is not None else None
        start_address = start_gf.name if start_gf else (await reverse_geocode(s_lat, s_lon) if s_lat is not None and s_lon is not None else None)
        end_address = end_gf.name if end_gf else (await reverse_geocode(lat, lon) if lat is not None and lon is not None else None)

        battery, fuel = telemetry.get("battery_level"), telemetry.get("fuel_level")
        used = max(0.0, round(prev["battery"] - battery, 1)) if prev.get("battery") is not None and battery is not None else 0.0
        drive = Drive(
            vin=vin, unseen=True, start_estimated=True, start_time=start_time, end_time=end_time,
            duration_seconds=max(0, int((end_time - start_time).total_seconds())),
            start_lat=s_lat, start_lon=s_lon, end_lat=lat, end_lon=lon,
            start_address=start_address, end_address=end_address,
            start_geofence_id=start_gf.id if start_gf else None, end_geofence_id=end_gf.id if end_gf else None,
            start_odometer=prev["odometer"], end_odometer=odometer, distance_km=float(km),
            start_ev_odometer=prev.get("ev_odometer"), end_ev_odometer=telemetry.get("ev_odometer_km"),
            # nobody saw the engine, but the odometers did (A5): without this the trip counted as electric
            engine_seen=engine_by_ev_odometer(float(km), prev.get("ev_odometer"), telemetry.get("ev_odometer_km")) or None,
            start_battery_pct=prev.get("battery"), end_battery_pct=battery, battery_used_pct=used,
            energy_consumed_kwh=round((used / 100.0) * (vehicle.battery_capacity_kwh or 19.27), 2),
            start_fuel=prev.get("fuel"), end_fuel=fuel,
            fuel_used_l=fuel_litres(prev.get("fuel"), fuel, vehicle.fuel_tank_liters) if prev.get("fuel") is not None and fuel is not None else None,
            outside_temp_avg=telemetry.get("outside_temp"), speed_avg_kmh=0.0, speed_max_kmh=0.0,       # nobody measured the speed
        )
        if not vehicle.has_tank:
            forget_petrol(drive)
        session.add(drive)
        await session.flush()
        _mem(vin).last_closed = {"id": drive.id, "end_time": now, "odometer": odometer, "lat": lat, "lon": lon}
        _LOGGER.info(f"Unseen trip recorded for {vin[-6:]} [Drive #{drive.id}]: {km} km between two stopped readings")
        return drive

    @classmethod
    async def _relocate_last_end(cls, session: AsyncSession, vehicle: Vehicle, now: datetime.datetime,
                                 lat: Optional[float], lon: Optional[float], odometer: Optional[float]) -> None:
        """The car has not moved since the last trip closed (same odometer) but the cloud now places it elsewhere: the trip
        ended there. Forgotten on a restart (memory only)."""
        last = _mem(vehicle.vin).last_closed
        if (last is None or lat is None or lon is None or odometer is None or last["odometer"] != odometer
                or last["lat"] is None or last["lon"] is None or now - last["end_time"] > RELOCATE_MAX_AGE
                or haversine_distance_meters(last["lat"], last["lon"], lat, lon) <= RELOCATE_METERS):
            return
        drive = await session.get(Drive, last["id"])
        if drive is None:
            _mem(vehicle.vin).last_closed = None
            return
        gf = await find_geofence(session, lat, lon, owner_id=vehicle.owner_id)
        drive.end_lat, drive.end_lon = lat, lon
        drive.end_geofence_id = gf.id if gf else None
        drive.end_address = gf.name if gf else await reverse_geocode(lat, lon)
        last.update({"lat": lat, "lon": lon})
        _LOGGER.info(f"Drive #{drive.id} of {vehicle.vin[-6:]} now ends where the cloud places the parked car: {drive.end_address}")


def _as_dict(raw: Any) -> Optional[Dict]:
    """A stored reading's raw data as a dict (the JSON column can come back as text)."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None
    return None


def _repeated_data(vin: str, raw: Optional[Dict], now: datetime.datetime) -> tuple:
    """(repeated, stale) for this reading: `repeated` when the car's clock is the one of the previous reading (the cloud answering
    the same data again), `stale` when it has not moved for STALE_DATA_MINUTES. A reading without a clock is never repeated."""
    clock = _car_clock(raw)
    if clock is None:
        return False, False
    seen = _mem(vin).car_clock
    if seen is None or seen["clock"] != clock:
        _mem(vin).car_clock = {"clock": clock, "since": now}
        # Data the car produced long ago is no news of motion either, even the first time it is seen (after a restart there is no
        # previous clock to compare with): 99 % of the fresh readings of a moving car are less than 0.2 min behind, and a car
        # frozen in a garage since the afternoon opened a trip at the first reading after a restart
        old = now - clock >= datetime.timedelta(minutes=STALE_DATA_MINUTES)
        return old, old
    return True, now - seen["since"] >= datetime.timedelta(minutes=STALE_DATA_MINUTES)


def _car_clock(raw: Optional[Dict]) -> Optional[datetime.datetime]:
    """When the car produced a reading (`time`, epoch ms), as naive UTC; None when it does not say."""
    try:
        return datetime.datetime.fromtimestamp(int((raw or {}).get("time")) / 1000, datetime.timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _end_trip_memory(vin: str) -> None:
    """The car has no trip under way any more: its open trip, last motion and switch-off time are dropped."""
    mem = _mem(vin)
    mem.active_drive = mem.last_motion_at = mem.hv_off_at = None


def _remember_idle(vin, now, lat, lon, odometer, battery, telemetry, is_moving) -> None:
    """Stores the last idle reading (the starting point if the next trip is detected late)."""
    if not is_moving:
        # A read without the realtime data keeps what the previous one knew: an empty odometer here hid the next unseen trip
        prev = _mem(vin).last_idle or {}
        keep = lambda key, value: value if value is not None else prev.get(key)              # noqa: E731
        _mem(vin).last_idle = {"time": now, "lat": keep("lat", lat), "lon": keep("lon", lon), "odometer": keep("odometer", odometer),
                           "battery": keep("battery", battery), "fuel": keep("fuel", telemetry.get("fuel_level")),
                           "ev_odometer": keep("ev_odometer", telemetry.get("ev_odometer_km"))}


def _on_away_from_last_idle(vin: str, telemetry: Dict, lat, lon, odometer) -> bool:
    """Whether this reading shows the car ON and standing (`ready`) more than RELOCATE_METERS from the last idle reading with the
    odometer still where that reading left it: the car has set off and waits at a traffic light or its garage door in its first
    kilometre (the odometer counts whole km). Kept as the «last idle reading», that point became the start of the trip about to
    begin (audit of 01-12-2026, N1). A car that is off is always where it says; so is one with no earlier reading to compare."""
    prev = _mem(vin).last_idle
    if telemetry.get("state") not in CAR_ON_STATES or prev is None or lat is None or lon is None or odometer is None:
        return False
    if prev.get("lat") is None or prev.get("lon") is None or prev.get("odometer") is None or odometer > prev["odometer"]:
        return False
    return haversine_distance_meters(prev["lat"], prev["lon"], lat, lon) > RELOCATE_METERS


def _on_with_more_km_than_last_idle(vin: str, telemetry: Dict, odometer) -> bool:
    """Whether this reading shows the car ON with at least one whole km more than the last idle reading, with no trip open: it
    has been driving and the cloud is late (a car asleep read `ready` with several km more, a second before its first moving
    reading). Kept as the «last idle reading», it became the start of the trip, which lost those km; left out, the
    trip is recovered from the reading before, and a car switched off there records them as a trip not seen. Its position is not
    looked at: in that reading it was still the one from before the drive."""
    prev = _mem(vin).last_idle
    if telemetry.get("state") not in CAR_ON_STATES or prev is None or odometer is None or prev.get("odometer") is None:
        return False
    return odometer >= prev["odometer"] + 1


def _raw_ev_odometer(raw: Optional[Dict]) -> Optional[float]:
    """The electric-only odometer of a stored reading (`electricRange`, the same key core/telemetry.py reads)."""
    try:
        value = float((raw or {}).get("electricRange"))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None
