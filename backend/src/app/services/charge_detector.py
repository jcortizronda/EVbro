"""Charging session detector and manager."""
from __future__ import annotations

import datetime
import logging
from typing import Dict, Optional, Sequence, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_timezone
from app.db.models import ChargePlan, ChargePoint, ChargingSession, Geofence, TelemetrySnapshot, Vehicle
from app.services import vehicle_runtime, zones
from app.services.electricity_tariffs import calculate_charging_session_cost
from app.services.energy_recalc import grid_kwh
from app.services.geofence import find_geofence, haversine_distance_meters, reverse_geocode
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

# Above this power the car cannot be on AC (its on-board charger tops out well below): it is a DC fast charger, whatever the plug says
DC_POWER_KW = 20.0


def grid_charging(telemetry: dict) -> bool:
    """Charging from the grid: cable connected and `chargeState = 1`. On the road the combustion engine of a PHEV also charges
    the battery and the car reports it as `chargeState = 1` (seen on 04-11-2026 at 69 km/h, 22 kW into the battery): without
    the cable that is not a charge, neither for the sessions nor for the trips nor for the alerts."""
    return bool(telemetry.get("cable_connected")) and bool(telemetry.get("is_charging"))


def lacks_charge_data(telemetry: dict) -> bool:
    """The read brought neither battery nor charging power: the cloud's realtime answer is missing and only the location or
    the trips endpoint replied (06-11-2026, four times in one night). `is_charging` is then a default, not something the car
    said, so it says nothing about the charge."""
    return telemetry.get("battery_level") is None and telemetry.get("charge_power_kw") is None


def charge_state_reported(telemetry: dict) -> bool:
    """Did the car say whether it is charging (`chargeState` in the raw reading)? When it did, that is the answer: the power
    is |voltage × current| of the battery and also moves when the climate runs with the cable in (24-11-2026: 2.5 kW at
    100 % with `chargeState = 2` and the cabin warming before a departure, recorded as a 0 kWh charge; 18-11-2026: 85 min at
    `chargeState = 0` with the climate on, the battery going down)."""
    return (telemetry.get("raw_data") or {}).get("chargeState") not in (None, "")


# How much of a late-seen charge's curve the line that dates its start is fitted on (`fitted_start`)
FIT_WINDOW = datetime.timedelta(minutes=30)


def paced_start(before_at: datetime.datetime, before_pct: float, seen_at: datetime.datetime, seen_pct: float,
                power_kw: Optional[float], capacity_kwh: float) -> Optional[datetime.datetime]:
    """When a charge seen late began, from its own pace: the points gained since the last idle reading, at the power of the reading
    that first sees it charging (calculations audit of 27-11-2026, A2). Kept between those two readings; None without a usable power.
    Checked on 48 charges of the real server that were seen on time, as if seen 20–40 min late: 2.7 min off on average (5.3 for nine
    in ten), against the 21 min late of the detection time used before."""
    if not power_kw or power_kw < 0.5 or seen_pct <= before_pct or not capacity_kwh:
        return None
    hours = (seen_pct - before_pct) * (capacity_kwh / 100.0) / power_kw
    return max(before_at, seen_at - datetime.timedelta(hours=hours))


def fitted_start(points: Sequence[Tuple[datetime.datetime, float]], start_pct: float, not_before: datetime.datetime,
                 window: datetime.timedelta = FIT_WINDOW) -> Optional[datetime.datetime]:
    """When a charge seen late began, from its whole first stretch instead of one reading: the least-squares line of battery % against
    time over the first `window` of its curve, taken back to the battery it started with (calculations audit A2, method 2). It needs
    neither the capacity nor the power. Kept between `not_before` (the last idle reading) and the first curve point; None with fewer
    than three points, less than two points gained or a line that does not rise.
    Checked on 35 AC charges of the real server that were seen on time, replayed as if seen 20, 30 and 40 min late (28-11-2026):
    2.1 min off on average (4.6 for nine in ten, no bias), against 3.4 (6.5, +1.1 late) of `paced_start` on the same cases. A longer
    window does worse (2.4 with 60 min, 2.9 with 90): the charge slows down towards the end."""
    if not points:
        return None
    first_at = points[0][0]
    xy = [((at - first_at).total_seconds() / 60.0, pct) for at, pct in points if at - first_at <= window]
    if len(xy) < 3 or xy[-1][1] - xy[0][1] < 2:
        return None
    mean_x, mean_y = sum(x for x, _ in xy) / len(xy), sum(y for _, y in xy) / len(xy)
    spread = sum((x - mean_x) ** 2 for x, _ in xy)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in xy) / spread if spread else 0.0       # points per minute
    if slope <= 0:
        return None
    began = first_at + datetime.timedelta(minutes=(start_pct - (mean_y - slope * mean_x)) / slope)
    return min(max(began, not_before), first_at)


def detect_charge_type(telemetry: dict, power_kw: float) -> str:
    """`dc` when the car reports the fast-charging gun or the power is beyond AC; otherwise `ac` (the default when nothing says DC)."""
    if telemetry.get("fast_charging") or (power_kw or 0.0) > DC_POWER_KW:
        return "dc"
    return "ac"

# PVPC charges priced with the fallback are priced again later (calculations audit E2): how often the job runs, how many charges
# per run, how long a charge waits before it is tried again, and after how long the fallback stays for good
REPRICE_EVERY = datetime.timedelta(minutes=30)
REPRICE_PER_RUN = 3
REPRICE_RETRY = datetime.timedelta(hours=6)
REPRICE_MAX_AGE = datetime.timedelta(days=30)
_LAST_REPRICE: Optional[datetime.datetime] = None
_REPRICE_TRIED: Dict[int, datetime.datetime] = {}


def _mem(vin: str) -> vehicle_runtime.ChargeState:
    """What this module remembers about the car (its open session, whether that was looked for after the start, a session paused
    with the cable in): its section of the car's memory (services/vehicle_runtime.py)."""
    return vehicle_runtime.of(vin).charge


def reset_state() -> None:
    """Forgets the repricing marks, as a restart of the process does (the tests start each one from here). What it remembers
    about each car is forgotten with the car's memory (services/vehicle_runtime.py)."""
    global _LAST_REPRICE
    _LAST_REPRICE = None
    _REPRICE_TRIED.clear()
# The cloud refreshing a stale position moves a charge (or a trip end) this far; GPS drift while parked stays well under it
RELOCATE_METERS = 250.0
DEFAULT_CAPACITY_KWH = 19.27
# A session left open across a restart is resumed if its last reading is this recent (and the car is still charging)
RESUME_MAX_AGE = datetime.timedelta(hours=3)
# A pause with the cable plugged in shorter than this joins both halves into one session
PAUSE_MERGE_MAX = datetime.timedelta(minutes=15)
# A first reading this many points above the last one means the charge began while no read got through (one is enough: parked and
# not charging, the battery does not go up; 27-11-2026, the owner: «que tome la batería menor»)
MISSED_START_MIN_POINTS = 1.0
# The read that falls when the schedule opens often comes a few seconds after the opening and still sees the car idle (it takes a
# moment to start): an opening this long before that read still counts, and the charge then starts at that read.
SCHEDULE_OPEN_GRACE = datetime.timedelta(minutes=10)
# A pace or curve estimate this close to the schedule's opening says the charge began at the opening (calculations audit A2)
SCHEDULE_SNAP = datetime.timedelta(minutes=15)


def choose_start(opened: Optional[datetime.datetime], estimate: Optional[datetime.datetime],
                 plugged_before: bool = False) -> Optional[datetime.datetime]:
    """Start of a late-seen charge when both the schedule's opening and an estimate from the charge's pace are known (calculations
    audit A2): the opening when the estimate falls within `SCHEDULE_SNAP` of it; otherwise the estimate, because the car was plugged
    in with the window already open. With the cable already in at the last idle reading that cannot be, and the opening wins too.
    Example: opening 02:00, estimate 02:07 → 02:00; estimate 02:40 (plugged in at 02:38) → 02:40."""
    if opened is None:
        return estimate
    if estimate is None or plugged_before or abs(estimate - opened) <= SCHEDULE_SNAP:
        return opened
    return estimate


def scheduled_start_between(plan: Optional[ChargePlan], after: datetime.datetime, before: datetime.datetime,
                            tz=None) -> Optional[datetime.datetime]:
    """When the charge began, if the user's charge schedule opened between two naive UTC instants (or up to
    `SCHEDULE_OPEN_GRACE` before the first, which then is the answer: the car was still starting at that read). The schedule's
    minute is in `tz`, the zone of the car's owner (services/zones.py; the server's when not given)."""
    if plan is None or plan.mode != "scheduled" or not plan.sched_enabled or plan.sched_start_min is None:
        return None
    tz = tz or get_timezone()
    local_day = before.replace(tzinfo=datetime.timezone.utc).astimezone(tz).date()
    for days_back in (0, 1):
        midnight = datetime.datetime.combine(local_day - datetime.timedelta(days=days_back), datetime.time(), tzinfo=tz)
        opened = (midnight + datetime.timedelta(minutes=plan.sched_start_min)).astimezone(datetime.timezone.utc).replace(tzinfo=None)
        if after - SCHEDULE_OPEN_GRACE < opened <= before:
            return max(opened, after)
    return None


class ChargeDetector:
    @classmethod
    def forget(cls, vin: str, charge_id: int) -> None:
        """A deleted charge (DELETE /api/charges/{id}): the car's memory forgets it if it was its pause or, defensively, its open one."""
        mem = _mem(vin)
        if mem.paused and mem.paused[0] == charge_id:
            mem.paused = None
        if mem.active_charge == charge_id:
            mem.active_charge = None

    @classmethod
    def has_active_charge(cls, vin: str) -> bool:
        return vehicle_runtime.peek(vin).charge.active_charge is not None

    @classmethod
    async def active_charge(cls, session: AsyncSession, vin: str) -> Optional[ChargingSession]:
        """The session open for this car right now (the one `process_snapshot` has just opened or carried on), or None."""
        charge_id = _mem(vin).active_charge
        return await session.get(ChargingSession, charge_id) if charge_id is not None else None

    @classmethod
    async def _missed_start(cls, session: AsyncSession, vin: str, telemetry: Dict, now: datetime.datetime) -> Optional[Tuple[datetime.datetime, float, Optional[float]]]:
        """Reads can fail for hours (05-11-2026: a charge begun at 20 % was first seen at 41 %), and with the car idle they come every
        30 minutes. If the car has not moved since its last reading without charging and the battery rose, the charge began in that
        gap: the time, battery and range it really started with. The time is estimated from the charge's own pace (`paced_start`),
        or is the schedule's opening when that fell in the gap and the estimate is near it (`choose_start`); only without either is
        it the detection time. The cable at that reading does not matter: it may have been plugged in afterwards (the
        battery it had then is the one it had when plugged in), and a car waking up as its schedule opens can report it unplugged
        (27-11-2026, 02:00:05: «cable 0», charging at 02:30 from 78 % and recorded from 83 %)."""
        battery, odometer = telemetry.get("battery_level"), telemetry.get("odometer_km")
        if battery is None or odometer is None:
            return None
        previous = (await session.execute(
            select(TelemetrySnapshot).where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.battery_level.is_not(None),
                                            TelemetrySnapshot.is_charging.is_(False))
            .order_by(TelemetrySnapshot.timestamp.desc()).limit(1)
        )).scalar_one_or_none()
        if previous is None or previous.odometer_km != odometer or battery - previous.battery_level < MISSED_START_MIN_POINTS:
            return None
        last_end = (await session.execute(select(func.max(ChargingSession.end_time)).where(ChargingSession.vin == vin))).scalar()
        if last_end is not None and last_end > previous.timestamp:
            return None                                           # that rise already belongs to the previous session
        between = (await session.execute(
            select(func.count()).select_from(TelemetrySnapshot).where(
                TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp > previous.timestamp,
                TelemetrySnapshot.timestamp < now - datetime.timedelta(seconds=5), TelemetrySnapshot.is_charging.is_(True))
        )).scalar()
        if between:
            # Reads in the gap already said «charging» without the cable (26-11-2026: 40 min at `chargeState = 1` and cable out,
            # the battery from 64 to 80 %, a PHEV charging from its engine while parked): that rise did not come from the plug
            return None
        opened = scheduled_start_between(await session.get(ChargePlan, vin), previous.timestamp, now, await zones.of_vin(session, vin))
        capacity = (await session.execute(select(Vehicle.battery_capacity_kwh).where(Vehicle.vin == vin))).scalar() or DEFAULT_CAPACITY_KWH
        paced = paced_start(previous.timestamp, previous.battery_level, now, battery, telemetry.get("charge_power_kw"), capacity)
        began = choose_start(opened, paced, bool(previous.cable_connected))
        return began or now, previous.battery_level, previous.electric_range_km

    @classmethod
    async def _refine_late_start(cls, session: AsyncSession, charge: ChargingSession) -> bool:
        """On closing a charge that was first seen late (its first curve point has more battery than it started with), dates its
        start again with the line through its curve (`fitted_start`), which is more exact than the single reading `_missed_start`
        had when it opened. A schedule opening in the gap wins under the same rule as on opening (`choose_start`). Left alone: a
        fast charge (its power is not steady) and a curve too short to fit. True if the start moved."""
        if charge.charge_type == "dc" or charge.start_battery_pct is None:
            return False
        points = (await session.execute(select(ChargePoint.timestamp, ChargePoint.battery_pct)
                                        .where(ChargePoint.charging_session_id == charge.id).order_by(ChargePoint.timestamp))).all()
        if not points or points[0][1] - charge.start_battery_pct < MISSED_START_MIN_POINTS:
            return False                                          # seen on time
        first_at = points[0][0]
        idle = (await session.execute(
            select(TelemetrySnapshot.timestamp, TelemetrySnapshot.cable_connected).where(TelemetrySnapshot.vin == charge.vin, TelemetrySnapshot.battery_level.is_not(None),
                                                      TelemetrySnapshot.is_charging.is_(False),
                                                      TelemetrySnapshot.timestamp < first_at - datetime.timedelta(seconds=5))
            .order_by(TelemetrySnapshot.timestamp.desc()).limit(1)
        )).one_or_none()
        if idle is None:
            return False
        fitted = fitted_start([(at, pct) for at, pct in points], charge.start_battery_pct, idle.timestamp)
        if fitted is None:
            return False
        opened = scheduled_start_between(await session.get(ChargePlan, charge.vin), idle.timestamp, first_at,
                                         await zones.of_vin(session, charge.vin))
        began = choose_start(opened, fitted, bool(idle.cable_connected))
        if began is None or began == charge.start_time:
            return False
        _LOGGER.info(f"Charge #{charge.id} seen late: start moved from {charge.start_time} to {began} UTC by its curve")
        charge.start_time = began
        return True

    @classmethod
    async def _last_reading(cls, session: AsyncSession, charge: ChargingSession) -> Tuple[datetime.datetime, Optional[float], Optional[float]]:
        """Time, battery and range of the session's last curve point (its start values when it has none)."""
        point = (await session.execute(
            select(ChargePoint).where(ChargePoint.charging_session_id == charge.id).order_by(ChargePoint.timestamp.desc()).limit(1)
        )).scalar_one_or_none()
        if point is None:
            return charge.start_time, charge.start_battery_pct, charge.start_range_km
        return point.timestamp, point.battery_pct, point.range_km

    @classmethod
    async def _recover_open_session(cls, session: AsyncSession, vehicle: Vehicle, now: datetime.datetime, charging_now: bool) -> Optional[int]:
        """After a restart the active session is no longer in memory. If the car is still charging and the open session had a
        recent reading, it carries on; otherwise it is closed at its last reading, so it never stays open forever."""
        vin = vehicle.vin
        _mem(vin).recovered = True
        open_charges = (await session.execute(
            select(ChargingSession).where(ChargingSession.vin == vin, ChargingSession.end_time.is_(None))
            .order_by(ChargingSession.start_time.desc())
        )).scalars().all()
        resumed: Optional[int] = None
        for charge in open_charges:
            last_at, battery, rng = await cls._last_reading(session, charge)
            if resumed is None and charging_now and now - last_at <= RESUME_MAX_AGE:
                resumed = charge.id
                _mem(vin).active_charge = charge.id
                _LOGGER.info(f"Open charging session resumed after a restart for {vin[-6:]} [Charge #{charge.id}]")
            else:
                await cls._close(session, vehicle, charge, last_at, battery, rng)
                _LOGGER.info(f"Charging session left open by a restart closed at its last reading for {vin[-6:]} [Charge #{charge.id}]")
        return resumed

    @classmethod
    async def _price(cls, session: AsyncSession, vehicle: Vehicle, charge: ChargingSession) -> None:
        """The cost of a closed charge from its geofence's tariff (0 €/kWh outside geofences). A cost typed by hand (`cost_typed`)
        is never replaced: a charge priced while it was still open, or during a pause it then resumed from, closed with the
        tariff's cost and kept the mark of a typed one (audit of 01-12-2026, N6). What was typed stays and the other figure
        follows the energy the charge ended with, as on a change of capacity."""
        if charge.cost_typed:
            energy = charge.kwh_used or grid_kwh(charge.kwh_added or 0.0, vehicle.charge_loss_pct)
            if charge.cost_typed == "total":
                paid = charge.charge_cost
                charge.effective_cost_per_kwh = round(paid / energy, 4) if paid is not None and energy > 0 else None
            elif charge.effective_cost_per_kwh is not None:
                charge.charge_cost = round(charge.effective_cost_per_kwh * energy, 2)
            return
        if not charge.geofence_id:
            # Outside geofences: 0 €/kWh by default (the real price can be entered on the charge)
            charge.effective_cost_per_kwh = 0.0
            charge.charge_cost = 0.0
            charge.cost_mode = "default"
            return
        gf = await session.get(Geofence, charge.geofence_id)
        # the curve, so an hourly tariff charges each hour for what the battery took in it (calculations A13); the start
        # reading first: a charge seen late begins before its first curve point
        points = (await session.execute(select(ChargePoint.timestamp, ChargePoint.battery_pct)
                                        .where(ChargePoint.charging_session_id == charge.id).order_by(ChargePoint.timestamp))).all()
        curve = [(charge.start_time, charge.start_battery_pct), *((t, b) for t, b in points), (charge.end_time, charge.end_battery_pct)]
        # the tariff bills the grid's kWh: the meter's when typed, else the battery's plus the sheet's charging losses (0 % unless
        # set; audit A1)
        energy = charge.kwh_used or grid_kwh(charge.kwh_added or 0.0, vehicle.charge_loss_pct)
        # the hours of a time-of-use tariff are those of the owner's clock (services/zones.py)
        cost_res = await calculate_charging_session_cost(gf, charge.start_time, charge.end_time, energy, curve,
                                                         tz=await zones.of_vin(session, vehicle.vin))
        charge.charge_cost = cost_res["total_cost"]
        charge.effective_cost_per_kwh = cost_res["effective_kwh_cost"]
        charge.cost_mode = cost_res["cost_mode"]

    @classmethod
    async def reprice_estimated_pvpc(cls) -> int:
        """Periodic job (poller loop): a charge priced with the PVPC fallback because the prices of its day were missing
        (`pvpc_estimated`, calculations audit E2) is priced again once they can be had. At most `REPRICE_PER_RUN` charges every
        `REPRICE_EVERY`, each one tried again only after `REPRICE_RETRY`, and none older than `REPRICE_MAX_AGE`: the price source
        is asked a handful of times an hour at most. Charges priced before 29-11-2026 are `pvpc` and are never touched. Uses the
        geofence's tariff as it is now (its margin and fallback). Returns how many got real prices."""
        global _LAST_REPRICE
        now = utcnow()
        if _LAST_REPRICE is not None and now - _LAST_REPRICE < REPRICE_EVERY:
            return 0
        _LAST_REPRICE = now
        for charge_id in [k for k, at in _REPRICE_TRIED.items() if now - at >= REPRICE_RETRY]:
            del _REPRICE_TRIED[charge_id]
        from app.db.session import async_session_factory
        fixed = 0
        async with async_session_factory() as session:
            candidates = (await session.execute(
                select(ChargingSession, Vehicle).join(Geofence, Geofence.id == ChargingSession.geofence_id)
                .join(Vehicle, Vehicle.vin == ChargingSession.vin)
                .where(ChargingSession.cost_mode == "pvpc_estimated", ChargingSession.end_time.is_not(None),
                       ChargingSession.end_time > now - REPRICE_MAX_AGE, Geofence.cost_mode == "pvpc")
                .order_by(ChargingSession.end_time).limit(50)
            )).all()
            for charge, vehicle in [row for row in candidates if row[0].id not in _REPRICE_TRIED][:REPRICE_PER_RUN]:
                _REPRICE_TRIED[charge.id] = now
                await cls._price(session, vehicle, charge)
                if charge.cost_mode != "pvpc_estimated":
                    fixed += 1
                    _REPRICE_TRIED.pop(charge.id, None)
                    _LOGGER.info(f"Charge #{charge.id} priced again with the PVPC of its day: {charge.charge_cost} €")
            await session.commit()
        return fixed

    @classmethod
    async def _close(cls, session: AsyncSession, vehicle: Vehicle, charge: ChargingSession, at: datetime.datetime,
                     battery: Optional[float], electric_range: Optional[float]) -> None:
        """Sets the end of a session, the energy gained and its cost."""
        charge.end_time = at
        charge.end_battery_pct = battery
        charge.end_range_km = electric_range
        await cls._refine_late_start(session, charge)
        charge.duration_seconds = max(0, int((at - charge.start_time).total_seconds()))
        await cls._settle(session, vehicle, charge)

    @classmethod
    async def _settle(cls, session: AsyncSession, vehicle: Vehicle, charge: ChargingSession) -> None:
        """The energy added and the cost of a charge from its start and end %."""
        # Estimate of the energy added (% gained times an approximate capacity)
        # Most Ebro / Chery PHEVs have ~19 kWh, EVs ~60-70 kWh
        if charge.start_battery_pct is not None and charge.end_battery_pct is not None:
            pct_gained = max(0.0, charge.end_battery_pct - charge.start_battery_pct)
            estimated_kwh = round((pct_gained / 100.0) * (vehicle.battery_capacity_kwh or DEFAULT_CAPACITY_KWH), 2)
            charge.kwh_added = estimated_kwh       # estimated: % gained × usable capacity (set on the vehicle)
            # kwh_used (energy from the grid) is NOT made up: only the user enters it (see PUT /charges/{id}/cost)

            await cls._price(session, vehicle, charge)
        await session.flush()

    @classmethod
    async def process_snapshot(
        cls,
        session: AsyncSession,
        vehicle: Vehicle,
        telemetry: Dict,
    ) -> Optional[ChargingSession]:
        """Processes a telemetry snapshot and manages the charging session's life cycle."""
        vin = vehicle.vin
        now = utcnow()

        if lacks_charge_data(telemetry):
            return None                                           # no news about the charge: neither an end nor a restart decision

        is_charging = telemetry.get("is_charging", False)
        cable_connected = telemetry.get("cable_connected", False)
        battery = telemetry.get("battery_level")
        voltage = telemetry.get("battery_voltage")
        current = telemetry.get("battery_current")
        power_kw = telemetry.get("charge_power_kw", 0.0) or 0.0
        lat = telemetry.get("latitude")
        lon = telemetry.get("longitude")

        # Only with the cable: `is_charging` on its own also fires when the engine charges the battery while driving (grid_charging)
        # The power alone only counts when the car did not say whether it is charging (see `charge_state_reported`)
        state_known = charge_state_reported(telemetry)
        charging_now = bool(cable_connected and (is_charging or (not state_known and power_kw > 0.5)))
        if not cable_connected:
            _mem(vin).paused = None                               # unplugged: whatever comes next is a new session

        active_charge_id = _mem(vin).active_charge
        if active_charge_id is None and not _mem(vin).recovered:
            active_charge_id = await cls._recover_open_session(session, vehicle, now, charging_now)

        # 1b. Charging again shortly after a pause, without unplugging: the same session carries on
        paused = _mem(vin).paused
        if active_charge_id is None and charging_now and paused and now - paused[1] <= PAUSE_MERGE_MAX:
            charge = await session.get(ChargingSession, paused[0])
            if charge is not None:
                charge.end_time = None
                charge.end_battery_pct = None
                charge.end_range_km = None
                active_charge_id = charge.id
                _mem(vin).active_charge = charge.id
                _LOGGER.info(f"Charging resumed after a short pause for {vin[-6:]} [Charge #{charge.id}]")
            _mem(vin).paused = None

        # 1. Start a new charging session
        if active_charge_id is None and charging_now:
            gf = await find_geofence(session, lat, lon, only_charging_spots=True, owner_id=vehicle.owner_id)
            addr = gf.name if gf else await reverse_geocode(lat, lon)      # a zone names the place: nothing is asked outside

            electric_range = telemetry.get("electric_range_km")   # 0 km is a reading, not a missing one: the total range is not the electric one (calculations E6)
            start_time, start_battery = now, battery
            missed = await cls._missed_start(session, vin, telemetry, now)
            if missed:
                start_time, start_battery, electric_range = missed
                _LOGGER.info(f"Charge of {vin[-6:]} first seen late: it began at {start_battery}% ({start_time} UTC)")
            new_session = ChargingSession(
                vin=vin,
                start_time=start_time,
                latitude=lat,
                longitude=lon,
                address=addr,
                geofence_id=gf.id if gf else None,
                start_battery_pct=start_battery,
                start_range_km=electric_range,
                max_charge_power_kw=power_kw,
                charge_type=detect_charge_type(telemetry, power_kw),
            )
            session.add(new_session)
            await session.flush()

            active_charge_id = new_session.id
            _mem(vin).active_charge = active_charge_id
            _LOGGER.info(f"New charging session started for {vin[-6:]} [Charge #{active_charge_id}]")

        # 2. Record the points of the charging curve
        if active_charge_id is not None:
            charge = await session.get(ChargingSession, active_charge_id)
            if not charge:
                _mem(vin).active_charge = None
                return None

            # A plugged-in car does not move: if the cloud now places it somewhere else, the position the charge was born with
            # was stale (04-11-2026: the cloud kept the morning's position for an hour, so a charge at home was «at work»)
            if lat is not None and lon is not None and charge.latitude is not None and charge.longitude is not None \
                    and haversine_distance_meters(charge.latitude, charge.longitude, lat, lon) > RELOCATE_METERS:
                gf = await find_geofence(session, lat, lon, only_charging_spots=True, owner_id=vehicle.owner_id)
                charge.latitude, charge.longitude = lat, lon
                charge.geofence_id = gf.id if gf else None
                charge.address = gf.name if gf else await reverse_geocode(lat, lon)
                _LOGGER.info(f"Charge #{charge.id} of {vin[-6:]} moved to where the cloud now places the car: {charge.address}")

            electric_range = telemetry.get("electric_range_km")   # 0 km is a reading, not a missing one: the total range is not the electric one (calculations E6)
            # The read that shows the cable out is not part of the charge: the battery may already be feeding the car (the climate,
            # 16-12-2026: 85 % plugged in, 84 % and 9.5 kW out of the battery in that read). No curve point, no power, no DC.
            unplugged_read = not cable_connected
            if battery is not None and not unplugged_read:
                point = ChargePoint(
                    charging_session_id=active_charge_id,
                    timestamp=now,
                    battery_pct=battery,
                    voltage=voltage,
                    current=current,
                    power_kw=telemetry.get("charge_power_kw"),     # missing stays missing: a 0 took a slice off the curve's kWh (E16)
                    range_km=electric_range,
                )
                session.add(point)

            if not unplugged_read and power_kw > (charge.max_charge_power_kw or 0.0):
                charge.max_charge_power_kw = round(power_kw, 2)
            if not unplugged_read and charge.charge_type != "dc" and detect_charge_type(telemetry, power_kw) == "dc":
                charge.charge_type = "dc"                         # the fast gun (or a DC power level) showed up mid-session

            # 3. Detect the end of the charge (cable unplugged or charge finished)
            charge_ended = not cable_connected or (not is_charging and (state_known or power_kw < 0.2))
            if charge_ended:
                if battery is None:
                    # No battery in the closing read: the last point of the curve, not an empty end (0 kWh and no cost)
                    _, battery, last_range = await cls._last_reading(session, charge)
                    electric_range = electric_range if electric_range is not None else last_range
                elif unplugged_read:
                    # Unplugged: the charge ends with what it reached plugged in, unless this read shows more (it went on
                    # charging between the last point and the unplugging)
                    _, last_pct, last_range = await cls._last_reading(session, charge)
                    if last_pct is not None and last_pct > battery:
                        battery = last_pct
                        electric_range = last_range if last_range is not None else electric_range
                await cls._close(session, vehicle, charge, now, battery, electric_range)
                if cable_connected:
                    _mem(vin).paused = (charge.id, now)
                _LOGGER.info(
                    f"Charge finished for {vin[-6:]} [Charge #{charge.id}]: "
                    f"+{charge.kwh_added} kWh ({charge.start_battery_pct}% → {charge.end_battery_pct}%) "
                    f"in {charge.duration_seconds // 60} min."
                )
                _mem(vin).active_charge = None
                return charge

        return None
