"""Re-estimate the energy of past drives and charges when the car sheet's battery capacity changes.

EVbro never measures energy: a drive's kWh are its battery points spent × the sheet's capacity, and a charge's kWh added are
the points gained × the same capacity (charge_detector.py, trip_detector.py). A car whose sheet had no capacity when those rows
were written got the default (19.27 kWh), so an S900 with 34.5 kWh ended up with roughly half of its real figures. When the
owner sets or corrects the capacity, everything estimated from it is recomputed here, including the cost of charges priced per
kWh (manual price or geofence tariff: the effective €/kWh stays, the kWh change). A total typed by hand (`cost_typed`, since
01-12-2026) keeps its euros and only its €/kWh changes. Charges with a meter reading (`kwh_used`)
keep their cost: what was paid is the grid energy, not the estimate. Drives edited by hand are recomputed too: there is no flag
that tells them apart, and the sheet's capacity is the single source for this estimate (docs/costs.md, «Energía estimada»).

The sheet's charging losses (`charge_loss_pct`, 0 by default) turn the battery's kWh into the grid's, which is what a tariff bills
(calculations audit A1): `grid_kwh()`. They only change what a charge costs, never its kWh added.
"""
from __future__ import annotations

import logging
from typing import Dict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChargingSession, Drive, Refuel, Vehicle

_LOGGER = logging.getLogger(__name__)

# cost modes that come from a geofence's tariff: the ones a change of the losses reprices (a price or total typed by hand is kept;
# "default" and "free" cost nothing)
_TARIFF_FREE_MODES = (None, "manual", "default", "free")


def grid_kwh(battery_kwh: float | None, loss_pct: float | None) -> float:
    """The grid energy behind `battery_kwh` when `loss_pct` % of it is lost on the way (charger, cable, heat). 0 % (the default)
    returns the battery's kWh as they are."""
    kwh = battery_kwh or 0.0
    loss = min(max(loss_pct or 0.0, 0.0), 40.0)
    return round(kwh / (1.0 - loss / 100.0), 2) if loss else kwh


async def recalculate_for_capacity(session: AsyncSession, vehicle: Vehicle) -> Dict[str, int]:
    """Rewrites `energy_consumed_kwh` of the drives and `kwh_added` (+ per-kWh cost) of the charges of `vehicle` with its current
    capacity. Returns how many rows of each kind changed. Does nothing without a capacity."""
    capacity = vehicle.battery_capacity_kwh
    if not capacity:
        return {"drives": 0, "charges": 0}
    drives = (await session.execute(select(Drive).where(Drive.vin == vehicle.vin, Drive.battery_used_pct > 0))).scalars().all()
    for d in drives:
        d.energy_consumed_kwh = round(d.battery_used_pct / 100.0 * capacity, 2)
    charges = (await session.execute(select(ChargingSession).where(ChargingSession.vin == vehicle.vin, ChargingSession.start_battery_pct.isnot(None),
                                                                    ChargingSession.end_battery_pct.isnot(None)))).scalars().all()
    for c in charges:
        gained = max(0.0, (c.end_battery_pct or 0.0) - (c.start_battery_pct or 0.0))
        c.kwh_added = round(gained / 100.0 * capacity, 2)
        if c.kwh_used:
            continue                                         # priced on the meter's kWh, which the capacity does not change
        if c.cost_typed == "total":
            # a total typed from the invoice is what was paid: only its €/kWh follows the new energy (data review of 01-12-2026, D8)
            energy = grid_kwh(c.kwh_added, vehicle.charge_loss_pct)
            if c.charge_cost is not None:
                c.effective_cost_per_kwh = round(c.charge_cost / energy, 4) if energy > 0 else None
        elif c.effective_cost_per_kwh is not None:
            c.charge_cost = round(c.effective_cost_per_kwh * grid_kwh(c.kwh_added, vehicle.charge_loss_pct), 2)
    # Charges typed by hand as «battery %» (no charger kWh): their kWh follow the capacity too (calculations E15), and their cost
    # by what was typed (`cost_typed`; audit of 01-12-2026, N6): a total keeps its euros and its €/kWh follows, a price per kWh
    # keeps its €/kWh and its cost follows, over the battery's kWh as when the charge was typed (services/manual_charges.py).
    # The ones typed before 01-12-2026 do not say which of the two it was: their cost is left alone, as before.
    typed = (await session.execute(select(ChargingSession).where(ChargingSession.vin == vehicle.vin, ChargingSession.manual.is_(True),
                                                                  ChargingSession.battery_gain_pct.isnot(None),
                                                                  ChargingSession.kwh_used.is_(None)))).scalars().all()
    for c in typed:
        c.kwh_added = round(c.battery_gain_pct / 100.0 * capacity, 2)
        if c.cost_typed == "total" and c.charge_cost is not None:
            c.effective_cost_per_kwh = round(c.charge_cost / c.kwh_added, 4) if c.kwh_added > 0 else None
        elif c.cost_typed == "price" and c.effective_cost_per_kwh is not None:
            c.charge_cost = round(c.effective_cost_per_kwh * c.kwh_added, 2)
    await session.flush()
    _LOGGER.info("Energy re-estimated with %.2f kWh capacity for %s: %d drives and %d charges", capacity, vehicle.vin[-6:], len(drives),
                 len(charges) + len(typed))
    return {"drives": len(drives), "charges": len(charges) + len(typed)}


async def recalculate_for_charge_loss(session: AsyncSession, vehicle: Vehicle) -> int:
    """New charging losses on the sheet: the detected charges priced by a geofence's tariff are billed again over the grid kWh
    (their effective €/kWh stays). Charges with a meter reading, manual charges and costs typed by hand are not touched; charges
    outside a geofence stay at 0 €. Returns how many charges changed."""
    charges = (await session.execute(select(ChargingSession).where(
        ChargingSession.vin == vehicle.vin, ChargingSession.manual.isnot(True), ChargingSession.kwh_used.is_(None),
        ChargingSession.effective_cost_per_kwh.isnot(None), ChargingSession.kwh_added.isnot(None)))).scalars().all()
    changed = 0
    for c in charges:
        if c.cost_mode in _TARIFF_FREE_MODES:
            continue
        c.charge_cost = round(c.effective_cost_per_kwh * grid_kwh(c.kwh_added, vehicle.charge_loss_pct), 2)
        changed += 1
    await session.flush()
    _LOGGER.info("Charges repriced with %.1f %% charging losses for %s: %d", vehicle.charge_loss_pct or 0.0, vehicle.vin[-6:], changed)
    return changed


async def recalculate_for_tank(session: AsyncSession, vehicle: Vehicle) -> Dict[str, int]:
    """The fuel counterpart: the litres of the drives and of the detected refuels are tank points × the sheet's tank, worked out once,
    when each closed. A sheet without a tank used 50 L until the model filled in the real one (60/70 L), so those litres stayed a
    fifth or a third short (calculations audit, 27-11-2026). Litres typed by the user are not touched; a refuel cost worked out from
    its price per litre follows the litres, a total typed by hand does not. A detected refuel's litres per tank point are the
    detector's own (`RefuelDetector._litres_per_point`): the median of the typed tickets with three or more of them, the tank ÷ 100
    otherwise (calculations audit A9). With tank ÷ 100 here, changing the tank undid that calibration (data review of 01-12-2026, D5)."""
    from app.services.refuel_detector import RefuelDetector
    from app.services.trip_detector import fuel_litres

    tank = vehicle.fuel_tank_liters
    if not tank:
        return {"drives": 0, "refuels": 0}
    drives = (await session.execute(select(Drive).where(Drive.vin == vehicle.vin, Drive.start_fuel.isnot(None), Drive.end_fuel.isnot(None)))).scalars().all()
    for d in drives:
        d.fuel_used_l = fuel_litres(d.start_fuel + (d.fuel_refuelled_pct or 0.0), d.end_fuel, tank)
    refuels = (await session.execute(select(Refuel).where(Refuel.vin == vehicle.vin, Refuel.detected.is_(True), Refuel.liters_entered.is_(False),
                                                          Refuel.fuel_before_pct.isnot(None), Refuel.fuel_after_pct.isnot(None)))).scalars().all()
    per_point = await RefuelDetector._litres_per_point(session, vehicle) if refuels else tank / 100.0
    for r in refuels:
        old = r.liters
        r.liters = round(max(0.0, r.fuel_after_pct - r.fuel_before_pct) * per_point, 2)
        if r.price_per_liter is not None and r.total_cost is not None and old is not None and abs(r.total_cost - r.price_per_liter * old) < 0.02:
            r.total_cost = round(r.price_per_liter * r.liters, 2)          # it came from the price: it follows the litres
    await session.flush()
    _LOGGER.info("Fuel re-estimated with a %.0f L tank for %s: %d drives and %d refuels", tank, vehicle.vin[-6:], len(drives), len(refuels))
    return {"drives": len(drives), "refuels": len(refuels)}
