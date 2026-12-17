"""Refuel detector: a rise of the tank level with the car stopped.

The car reports the level as a % (`oilSurplus`) that drops while driving and rises when refuelling. The LOWEST level since the last
refuel is kept and, when a reading with the car stopped is at least `FUEL_JUMP_PCT` points above it, there is a refuel. The litres
are an estimate (% points × tank size, configurable on the vehicle). When the car was at a station of the Ministry's list, the
refuel takes its name and its 95 E5 price of the day, and so its cost (services/fuel_stations.py); otherwise the user adds it.

The rise may only show up once the car is moving again: the cloud is read every minute or two, and a quick stop at the pump
can end before the next reading (05-11-2026: 5 % stopped at the station, 43 % two minutes later at 139 km/h; the refuel was
only «seen» at the next stop, 140 km on, as 5 % → 23 %). So a rise counts when the car is stopped now OR was stopped in the
previous reading; in the second case the refuel takes the time, position and odometer of that stop.

Caveats: a 0 % reading that later «comes back» is not a refuel (the car sometimes sends it before reading the tank), and two
refuels less than `MIN_GAP` apart are not recorded.
"""
from __future__ import annotations

import datetime
import logging
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Refuel, TelemetrySnapshot, Vehicle
from app.services import fuel_discounts, fuel_stations, vehicle_runtime
from app.services.geofence import reverse_geocode
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

FUEL_JUMP_PCT = 8.0                                  # ≈ 4 L in a 50 L tank; the gauge wobbles by 2-3 points
MIN_GAP = datetime.timedelta(minutes=30)



async def _reattribute(session: AsyncSession, vin: str, at: datetime.datetime) -> None:
    """The trips around a refuel get its points (services/trip_detector.py, `reattribute_refuels`): it is often recorded after the
    trip it belongs to has closed. A failure here never loses the refuel."""
    from app.services.trip_detector import reattribute_refuels
    try:
        changed = await reattribute_refuels(session, vin, at)
        if changed:
            _LOGGER.info("Refuel of %s: %d trip(s) got its points", vin[-6:], changed)
    except Exception as e:                                              # noqa: BLE001
        _LOGGER.warning("The trips around the refuel could not be updated: %s", e)


def _mem(vin: str) -> vehicle_runtime.RefuelState:
    """What this module remembers about the car (its lowest level, its last refuel, its last stop, a refuel settling): its section
    of the car's memory (services/vehicle_runtime.py)."""
    return vehicle_runtime.of(vin).refuel
SETTLE_WINDOW = datetime.timedelta(minutes=15)
CALIBRATION_MIN_TICKETS = 3


def litres_per_point(tank_liters: Optional[float], tickets: List[float]) -> float:
    """Litres one tank point is worth: the median of «ticket litres ÷ points the gauge rose» with three or more refuels whose litres
    were typed, otherwise the sheet's tank ÷ 100 (the gauge need not be linear nor reach the sheet's litres; calculations A9)."""
    usable = sorted(t for t in tickets if t and t > 0)
    if len(usable) >= CALIBRATION_MIN_TICKETS:
        return usable[len(usable) // 2] if len(usable) % 2 else (usable[len(usable) // 2 - 1] + usable[len(usable) // 2]) / 2
    return (tank_liters or 50.0) / 100.0


class RefuelDetector:
    @classmethod
    async def _baseline(cls, session: AsyncSession, vin: str, now: datetime.datetime) -> Optional[float]:
        """After a restart there is no level in memory: take the one of the last stored reading."""
        if _mem(vin).fuel_low is not None:
            return _mem(vin).fuel_low
        row = (await session.execute(
            select(TelemetrySnapshot.fuel_level)
            .where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp < now - datetime.timedelta(seconds=1),
                   TelemetrySnapshot.fuel_level.is_not(None), TelemetrySnapshot.fuel_level > 0)
            .order_by(TelemetrySnapshot.timestamp.desc()).limit(1)
        )).first()
        return row[0] if row else None

    @classmethod
    async def _level_before(cls, session: AsyncSession, vin: str, now: datetime.datetime, low: float) -> float:
        """The tank level before the rise: the median of the last three readings before it. The lowest level since the last
        refuel is the real one minus the gauge's wobble (+1 to +2 L on a 50–70 L tank; calculations A9). Never below that minimum."""
        rows = (await session.execute(
            select(TelemetrySnapshot.fuel_level)
            .where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp < now - datetime.timedelta(seconds=1),
                   TelemetrySnapshot.fuel_level.is_not(None), TelemetrySnapshot.fuel_level > 0)
            .order_by(TelemetrySnapshot.timestamp.desc()).limit(3))).scalars().all()
        levels = sorted(r for r in rows if r is not None and r < low + FUEL_JUMP_PCT)     # not a reading already after the pump
        return max(low, levels[len(levels) // 2]) if levels else low

    @classmethod
    async def _litres_per_point(cls, session: AsyncSession, vehicle: Vehicle) -> float:
        tickets = (await session.execute(
            select(Refuel.liters, Refuel.fuel_before_pct, Refuel.fuel_after_pct)
            .where(Refuel.vin == vehicle.vin, Refuel.liters_entered.is_(True), Refuel.fuel_before_pct.is_not(None),
                   Refuel.fuel_after_pct.is_not(None)))).all()
        ratios = [lit / (after - before) for lit, before, after in tickets if lit and after - before >= FUEL_JUMP_PCT]
        return litres_per_point(vehicle.fuel_tank_liters, ratios)

    @classmethod
    async def _settle(cls, session: AsyncSession, vehicle: Vehicle, fuel: float, odometer: Optional[float], now: datetime.datetime) -> None:
        """A higher level in the minutes after a refuel (the gauge settling) raises its «after» and its litres."""
        open_ = _mem(vehicle.vin).settling
        if not open_:
            return
        moved = odometer is not None and open_["odometer"] is not None and odometer - open_["odometer"] > 2.0
        if now - open_["at"] > SETTLE_WINDOW or moved:
            _mem(vehicle.vin).settling = None
            return
        refuel = await session.get(Refuel, open_["id"])
        if refuel is None or refuel.liters_entered or fuel <= (refuel.fuel_after_pct or 0):
            return
        per_point = await cls._litres_per_point(session, vehicle)
        refuel.fuel_after_pct = fuel
        refuel.liters = round((fuel - refuel.fuel_before_pct) * per_point, 2)
        if refuel.price_per_liter is not None:
            refuel.total_cost = round(refuel.price_per_liter * refuel.liters, 2)
        _mem(vehicle.vin).fuel_low = fuel
        await _reattribute(session, vehicle.vin, refuel.timestamp)
        _LOGGER.info("Refuel #%s settled at %.0f%% (~%s L)", refuel.id, fuel, refuel.liters)

    @classmethod
    async def process_snapshot(cls, session: AsyncSession, vehicle: Vehicle, telemetry: Dict) -> Optional[Refuel]:
        vin = vehicle.vin
        fuel = telemetry.get("fuel_level")
        # An electric car has no tank: whatever its cloud may send as a fuel level (a 0 or a stray value) is never a refuel
        if fuel is None or not vehicle.has_tank:
            return None
        now = utcnow()
        stopped = (telemetry.get("speed_kmh") or 0.0) <= 2.0 and telemetry.get("state") != "driving"
        prev_stop = _mem(vin).prev_stop
        _mem(vin).prev_stop = {"time": now, "fuel": fuel, "odometer": telemetry.get("odometer_km"),
                           "lat": telemetry.get("latitude"), "lon": telemetry.get("longitude")} if stopped else None
        await cls._settle(session, vehicle, fuel, telemetry.get("odometer_km"), now)
        low = await cls._baseline(session, vin, now)
        if low is None or (fuel <= 0 and low > 2.0):
            # first reading, or a 0 % from a tank that was not nearly empty: an invalid reading, it counts for nothing
            if low is None and fuel > 0:
                _mem(vin).fuel_low = fuel
            return None

        if fuel <= low:
            _mem(vin).fuel_low = fuel                                       # consumption: the minimum goes down
            return None
        if fuel - low < FUEL_JUMP_PCT:
            return None                                                 # wobble
        # The pump stop may have ended before this reading: the rise is a refuel if the car is stopped now or was in the
        # previous reading (measured against that reading, so a wobble while stopped plus sloshing on the road is not one)
        at = None
        if stopped:
            at = {"time": now, "odometer": telemetry.get("odometer_km"), "lat": telemetry.get("latitude"), "lon": telemetry.get("longitude")}
        elif prev_stop is not None and fuel - prev_stop["fuel"] >= FUEL_JUMP_PCT:
            at = prev_stop
        if at is None:
            return None                                                 # a rise while moving: nothing
        last = _mem(vin).last_refuel_at
        if last and now - last < MIN_GAP:
            _mem(vin).fuel_low = fuel
            return None

        lat, lon = at["lat"], at["lon"]
        address = await reverse_geocode(lat, lon) if lat is not None and lon is not None else None
        before = await cls._level_before(session, vin, now, low)
        liters = round((fuel - before) * await cls._litres_per_point(session, vehicle), 2)     # two decimals, like a ticket
        refuel = Refuel(vin=vin, timestamp=at["time"], odometer=at["odometer"], fuel_before_pct=before, fuel_after_pct=fuel,
                        liters=liters, latitude=lat, longitude=lon, address=address, detected=True,
                        full_tank=None)                 # the gauge decides (>= 95 %) until the user says otherwise
        # the station where the car was and its price of the day (the Ministry's list): the cost comes out without typing it
        try:
            await fuel_stations.price_refuel(refuel, await fuel_discounts.for_space(session, vehicle.owner_id))
        except Exception as e:                                          # noqa: BLE001 — a refuel without a price is still a refuel
            _LOGGER.warning("The refuel could not be priced from the station list: %s", e)

        session.add(refuel)
        await session.flush()
        await _reattribute(session, vin, refuel.timestamp)
        _mem(vin).fuel_low = fuel
        _mem(vin).last_refuel_at = now
        _mem(vin).settling = {"id": refuel.id, "at": now, "odometer": telemetry.get("odometer_km")}
        _LOGGER.info(f"Refuel detected for {vin[-6:]}: {before:.0f}% -> {fuel:.0f}% (~{liters} L) [Refuel #{refuel.id}]")
        return refuel
