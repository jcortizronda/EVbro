"""One-off repair of the charges stored before 16-12-2026 (run once per database, at start-up, by the process that polls).

Until then a charge that ended because the cable came out was closed with the read that showed it unplugged, and that read went
into the curve too. The battery may already be feeding the car in it (the climate on: 85 % plugged in, 84 % and 9.5 kW out of the
battery in that read), so the charge lost the points it had reached, showed that power as its maximum and could end at 0 kWh,
which was priced as «free» at a place that bills. charge_detector.py no longer does either; this puts the stored charges right:

- the closing point is dropped when the car's snapshot of that moment shows the cable out;
- the maximum power is taken again from the points that are left;
- the end % becomes the last point's when that one is higher, and the energy and cost follow it;
- a charge with no energy at a place with a tariff is priced again: 0 €, under that tariff, not «free».

A charge with a cost typed by hand keeps it (`_price` already does). Manual charges are never touched.
"""
from __future__ import annotations

import datetime
import logging
from typing import Dict

from sqlalchemy import select

from app.db.models import AppSetting, ChargePoint, ChargingSession, Geofence, TelemetrySnapshot, Vehicle
from app.services.charge_detector import ChargeDetector

_LOGGER = logging.getLogger(__name__)

DONE_SETTING = "charge_repair_unplugged_20261216"
SNAPSHOT_WINDOW = datetime.timedelta(seconds=10)    # the snapshot and the charge's closing point are written in the same read


async def _unplugged_at(session, vin: str, at: datetime.datetime) -> bool:
    """Whether the car's snapshot nearest to `at` (within a few seconds) shows the cable out."""
    rows = (await session.execute(
        select(TelemetrySnapshot.timestamp, TelemetrySnapshot.cable_connected)
        .where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp >= at - SNAPSHOT_WINDOW,
               TelemetrySnapshot.timestamp <= at + SNAPSHOT_WINDOW)
    )).all()
    if not rows:
        return False
    _, cable = min(rows, key=lambda r: abs((r[0] - at).total_seconds()))
    return cable is False


async def repair(session) -> Dict[str, int]:
    """Puts the stored charges right (see the module's docstring). Returns how many were changed, by kind."""
    counts = {"unplugged_points": 0, "ends_raised": 0, "repriced": 0}
    charges = (await session.execute(
        select(ChargingSession).where(ChargingSession.end_time.is_not(None), ChargingSession.manual.is_(False))
        .order_by(ChargingSession.id)
    )).scalars().all()
    vehicles: Dict[str, Vehicle] = {}
    for charge in charges:
        vehicle = vehicles.get(charge.vin) or (await session.execute(
            select(Vehicle).where(Vehicle.vin == charge.vin))).scalar_one_or_none()
        if vehicle is None:
            continue
        vehicles[charge.vin] = vehicle
        points = (await session.execute(
            select(ChargePoint).where(ChargePoint.charging_session_id == charge.id).order_by(ChargePoint.timestamp)
        )).scalars().all()
        settle = False
        if points and points[-1].timestamp == charge.end_time and await _unplugged_at(session, charge.vin, charge.end_time):
            await session.delete(points[-1])
            points = points[:-1]
            counts["unplugged_points"] += 1
            powers = [p.power_kw for p in points if p.power_kw is not None]
            if powers:
                charge.max_charge_power_kw = round(max(powers), 2)
            if points and charge.end_battery_pct is not None and points[-1].battery_pct > charge.end_battery_pct:
                charge.end_battery_pct = points[-1].battery_pct
                if points[-1].range_km is not None:
                    charge.end_range_km = points[-1].range_km
                counts["ends_raised"] += 1
                settle = True
        if not settle and (charge.kwh_added or 0.0) <= 0.0 and charge.cost_mode == "free" and charge.geofence_id \
                and not charge.cost_typed:
            geofence = await session.get(Geofence, charge.geofence_id)
            if geofence is not None and (geofence.cost_mode or "fixed").lower() != "free":
                settle = True
                counts["repriced"] += 1
        if settle:
            await ChargeDetector._settle(session, vehicle, charge)
    await session.flush()
    return counts


async def run_once(session_factory) -> None:
    """`repair` once per database: a mark in `app_settings` says it ran."""
    async with session_factory() as session:
        if await session.get(AppSetting, DONE_SETTING) is not None:
            return
        counts = await repair(session)
        session.add(AppSetting(key=DONE_SETTING, value="1"))
        await session.commit()
    _LOGGER.info(f"Stored charges repaired (read after unplugging, «free» with no energy): {counts}")
