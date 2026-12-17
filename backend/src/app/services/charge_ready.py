"""«Batería a una hora»: the charge window that leaves the car at a chosen battery by a chosen time.

The car only knows a daily window (start + duration, `vehicle/charging.py`), so EVbro works the window out: the battery points
that are missing × the energy one point takes in that car, over the charging power, with a margin, starting so that it is done by
the chosen time. The window stays open `AFTER_MIN` past that time: a charge that runs late (a slower charger, a cold battery) goes
on to the chosen battery while the car is still plugged in, instead of being cut at the time. The charge manager
(`services/charge_manager.py`) sends it as an ordinary schedule, works it out again each time the car is plugged in (the battery
is not the same every day) and pauses the charge at the chosen battery with the same machinery as the battery target, so neither
the margin nor the extra hour overshoots.

**The energy of a point** is learned from the car's own home charges (`kwh_per_point`): the power the car reports × the minutes
each battery point took. Measured on the project's server on 10-12-2026 (47 cars, ~440 home charges, 13,000 one-point steps):
between 20 and 90 % a point costs the same energy all along (the % is a straight line), and that energy is above the usable
capacity of the car's card / 100: a median of +10 % on the S700, +6 % on the S800 and +4 % on the S900 (from −4 to +25 % car by
car). Over 90 % the S800 slows down (+15 % from 90 to 100, up to twice as long on the 95th and 96th points, the power dropping
5–10 %), the S700 barely (+7 %) and the S900 not on average, though the owner's took 23 % longer from 90 to 95 that day: the
points from `TOP_FROM` up are given `TOP_FACTOR` more time.

**The power** is, unless the user types one, the power the car reported while charging in its last AC charges at the place where
it is (its geofence, or within `HINT_NEAR_M` of it): the slowest of them, not their average, and looked up again each time the
car is plugged in. It is the figure the car shows while charging and the one the energy of a point is measured with, so the two
go together. On 11-12-2026 the first mornings with the margin above: the owner's S900 (86 → 100 % at 2.7 kW, ready by 09:30) got
there at about 09:29; an S800 whose plan kept the 2.5 kW of the day it was saved charged at 3.33 kW and was at 90 % 1 h 27 min
early; an S700 kept at 2.5 kW charged at 2.14 kW that night (its home charges go from 2.1 to 2.5 kW, swinging between 1.6 and
2.5 within a charge) and was at 77–78 % instead of 80 % at its time. The energy of a point was right in the three.
"""
from __future__ import annotations

import datetime
import math
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChargingSession, TelemetrySnapshot, Vehicle
from app.services.geofence import find_geofence, haversine_distance_meters
from app.timeutil import utcnow
from app.vehicle.charging import CHARGE_MIN_DURATION_MIN
from app.vehicle.constants import MINUTES_PER_DAY

DEFAULT_CAPACITY_KWH = 19.27     # the same fallback as the charge detector's, for a car with no usable capacity on its card
# 5 % more time: the pause at the chosen battery stops it, a short window would leave it under. It was 10 % until 05-12-2026: the
# owner's S900 (17 → 85 % at 2.61 kW, ready by 10:00) charged at 2.76 kW and was paused at 85 % at 08:34, 1 h 24 min early.
MARGIN = 1.05
TOP_FROM = 90                    # from this battery up a point takes longer (see the module's docstring)
TOP_FACTOR = 1.20
# The window stays open this long past the chosen time (10-12-2026: the owner's S900, 75 → 100 % by 15:00 worked out with the
# card's capacity, still needed 40 min when its charge stopped at 95 %; the car itself had foreseen 3 h 45 min, the window was 3 h 25)
AFTER_MIN = 60
CARD_FACTOR = 1.08               # a car with no charges to learn from: a point costs 8 % more than the card's capacity / 100
LEARN_DAYS = 90                  # the car's charges looked at to learn the energy of a point
LEARN_FROM, LEARN_TO = 20, TOP_FROM   # the straight part of the curve
LEARN_MIN_STEPS = 20             # fewer one-point steps measured: the card's figure
LEARN_GAP_S = 6 * 60             # readings further apart than this are not the same stretch of a charge
LEARN_STEP_MIN_S, LEARN_STEP_MAX_S = 30, 60 * 60   # a step outside this is a reading problem, not a point
ROUND_MIN = 5                    # the window is given in whole 5-minute steps
MAX_DURATION_MIN = MINUTES_PER_DAY - 5
POWER_MIN_KW, POWER_MAX_KW = 0.5, 22.0
HINT_SAMPLES = 5                 # the last five charges at that place
HINT_LOOKBACK = 60               # charges of the car looked at to find them
HINT_NEAR_M = 200                # without a geofence: charges within this distance of where the car is
HINT_MIN_MINUTES = 30            # shorter charges say little about the charger
REFIT_MIN_DIFF = 15              # on plugging in, a window that changes less than this is not sent again


def needed_minutes(soc: float, pct: int, kwh_per_point: float, power_kw: float) -> int:
    """Minutes of charging from `soc` to `pct` % at `power_kw`, a point costing `kwh_per_point` (`TOP_FACTOR` more from `TOP_FROM`
    up), with the margin, in 5-minute steps; never under the hour the car demands (an already reached battery still gets that
    hour: the pause at the chosen battery stops it)."""
    soc, pct = float(soc), float(pct)
    low = max(0.0, min(pct, TOP_FROM) - soc)
    high = max(0.0, pct - max(soc, TOP_FROM))
    raw = (low + high * TOP_FACTOR) * kwh_per_point / power_kw * 60.0 * MARGIN
    return max(CHARGE_MIN_DURATION_MIN, int(math.ceil(raw / ROUND_MIN - 1e-9)) * ROUND_MIN)


def window_minutes(needed_min: int) -> int:
    """The window sent for `needed_min` of charging: it goes on `AFTER_MIN` past the chosen time, within the car's day."""
    return min(MAX_DURATION_MIN, needed_min + AFTER_MIN)


def window_start(ready_by_min: int, needed_min: int) -> int:
    """Local minute the window opens so that `needed_min` of charging are done by `ready_by_min`."""
    return (ready_by_min - needed_min) % MINUTES_PER_DAY


async def capacity_kwh(session: AsyncSession, vin: str) -> float:
    """Usable capacity on the car's card (filled from its model, `services/vehicle_profiles.py`), else the detector's default."""
    value = (await session.execute(select(Vehicle.battery_capacity_kwh).where(Vehicle.vin == vin))).scalar_one_or_none()
    return float(value) if value and value > 0 else DEFAULT_CAPACITY_KWH


def points_energy(rows: List[Any]) -> List[float]:
    """kWh of each one-point step from `LEARN_FROM` to `LEARN_TO` in these charging readings `(time, battery, kW)`, oldest first:
    the time from the first reading at a battery to the first at the next one × the mean power the car reported at both. A stretch
    ends at a gap of more than `LEARN_GAP_S` or when the battery drops; its first battery is left out (the car was already partway
    through it when the charge began or was first seen)."""
    out: List[float] = []
    first: Dict[int, datetime.datetime] = {}
    powers: Dict[int, List[float]] = {}
    lowest: Optional[int] = None
    prev: Optional[tuple] = None

    def close() -> None:
        for level, t0 in first.items():
            t1 = first.get(level + 1)
            if t1 is None or level == lowest or not LEARN_FROM <= level < LEARN_TO:
                continue
            seconds = (t1 - t0).total_seconds()
            if LEARN_STEP_MIN_S <= seconds <= LEARN_STEP_MAX_S:
                kw = (sum(powers[level]) / len(powers[level]) + sum(powers[level + 1]) / len(powers[level + 1])) / 2.0
                out.append(seconds / 3600.0 * kw)

    for ts, battery, kw in rows:
        level = int(round(battery))
        if prev is not None and ((ts - prev[0]).total_seconds() > LEARN_GAP_S or level < prev[1]):
            close()
            first, powers, lowest = {}, {}, None
        first.setdefault(level, ts)
        powers.setdefault(level, []).append(float(kw))
        lowest = level if lowest is None else min(lowest, level)
        prev = (ts, level)
    close()
    return out


async def kwh_per_point(session: AsyncSession, vin: str) -> float:
    """Energy one battery point takes in this car: learned from its home (AC) charges of the last `LEARN_DAYS` days
    (`points_energy`), else the card's capacity / 100 × `CARD_FACTOR`."""
    since = utcnow() - datetime.timedelta(days=LEARN_DAYS)
    rows = (await session.execute(
        select(TelemetrySnapshot.timestamp, TelemetrySnapshot.battery_level, TelemetrySnapshot.charge_power_kw).where(
            TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp >= since,
            TelemetrySnapshot.is_charging.is_(True), TelemetrySnapshot.cable_connected.is_(True),
            TelemetrySnapshot.fast_charging.isnot(True), TelemetrySnapshot.battery_level.is_not(None),
            TelemetrySnapshot.charge_power_kw > 0.3,
        ).order_by(TelemetrySnapshot.timestamp))).all()
    steps = points_energy(rows)
    if len(steps) >= LEARN_MIN_STEPS:
        return sum(steps) / len(steps)
    return await capacity_kwh(session, vin) / 100.0 * CARD_FACTOR


async def power_hint(session: AsyncSession, vin: str) -> Optional[Dict[str, Any]]:
    """The power of the car's last AC charges where it is now: `{"power_kw", "average_kw", "samples", "place"}`, `power_kw`
    being the slowest of them (the one the window is worked out with: a slow night must not leave it short) and `place` the
    geofence's name, or None for «near here». None when the car's position is unknown or nothing charged there."""
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None or vehicle.latitude is None or vehicle.longitude is None:
        return None
    zone = await find_geofence(session, vehicle.latitude, vehicle.longitude, owner_id=vehicle.owner_id)
    rows = (await session.execute(
        select(ChargingSession).where(
            ChargingSession.vin == vin, ChargingSession.end_time.is_not(None), ChargingSession.manual.is_(False),
            ChargingSession.kwh_added > 0, ChargingSession.duration_seconds >= HINT_MIN_MINUTES * 60,
        ).order_by(ChargingSession.start_time.desc()).limit(HINT_LOOKBACK))).scalars().all()

    def here(c: ChargingSession) -> bool:
        if zone is not None:
            return c.geofence_id == zone.id
        return (c.latitude is not None and c.longitude is not None
                and haversine_distance_meters(c.latitude, c.longitude, vehicle.latitude, vehicle.longitude) <= HINT_NEAR_M)

    picked = [c for c in rows if (c.charge_type or "ac") != "dc" and here(c)][:HINT_SAMPLES]
    if not picked:
        return None
    powers = []
    for c in picked:
        # the power the car reported while charging; a charge with no such readings (seen late, imported), its kWh over its hours
        kw = (await session.execute(select(func.avg(TelemetrySnapshot.charge_power_kw)).where(
            TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp >= c.start_time, TelemetrySnapshot.timestamp <= c.end_time,
            TelemetrySnapshot.is_charging.is_(True), TelemetrySnapshot.charge_power_kw > 0.3))).scalar_one_or_none()
        powers.append(float(kw) if kw else c.kwh_added / (c.duration_seconds / 3600.0))
    return {"power_kw": round(min(powers), 2), "average_kw": round(sum(powers) / len(powers), 2), "samples": len(picked),
            "place": zone.name if zone is not None else None}


def valid_power(power_kw: Optional[float]) -> bool:
    return power_kw is not None and POWER_MIN_KW <= power_kw <= POWER_MAX_KW
