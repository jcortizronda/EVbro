"""State of a car's maintenance, shared by the API and the alerts: each task's health, the official services done and the ITV.

It lived in the route modules, and services/maintenance_alerts.py imported it from there (structure audit of 27-11-2026, M2).
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MaintenanceItem, MaintenanceLog, Vehicle
from app.i18n import _
from app.services import maintenance_official as official
from app.services import odometer as odometer_readings

# How much the car is driven, for the expected date of a service by km (calculations audit A18): the km of the last 90 days, or of
# the readings there are if fewer, with at least KM_PACE_MIN_DAYS of them
KM_PACE_WINDOW = datetime.timedelta(days=90)
KM_PACE_MIN_DAYS = 14


async def km_per_day(session: AsyncSession, vehicle: Vehicle, now: datetime.datetime) -> Optional[float]:
    """Km per day over the last 90 days, from the odometer readings the car gave (trips, detected refuels, the delivery, now:
    services/odometer.py). When the readings start later than 90 days ago, over the days they cover; None with less than 14 days
    or no km. Example: 2,700 km in 90 days → 30 km/day."""
    points = await odometer_readings.readings(session, vehicle)
    if len(points) < 2:
        return None
    start = max(now - KM_PACE_WINDOW, points[0][0])
    days = (now - start).total_seconds() / 86400.0
    if days < KM_PACE_MIN_DAYS:
        return None
    first, last = odometer_readings.at(points, start), odometer_readings.at(points, now)
    if first is None or last is None or last <= first:
        return None
    return (last - first) / days


def calculate_item_health(item: MaintenanceItem, current_odo: float, now: datetime.datetime) -> Dict[str, Any]:
    """Computes the health status, remaining km/days and wear percentage."""
    rem_km = None
    if item.next_due_odometer is not None:
        rem_km = round(item.next_due_odometer - current_odo, 1)

    rem_days = None
    if item.next_due_date is not None:
        rem_days = (item.next_due_date.date() - now.date()).days

    # status: 'due' (overdue), 'warning' (coming up), 'ok' (fine)
    status = "ok"
    if (rem_km is not None and rem_km <= 0) or (rem_days is not None and rem_days <= 0):
        status = "due"
    elif (rem_km is not None and rem_km <= 1500) or (rem_days is not None and rem_days <= 30):
        status = "warning"

    # progress from 0% to 100% of the interval used
    # whichever comes first, km or time (calculations E12: «12 months» stayed at 0 % until the day it was due)
    progress_pct = 0.0
    if item.interval_km and item.last_service_odometer is not None:
        km_done = max(0.0, current_odo - item.last_service_odometer)
        progress_pct = min(100.0, round((km_done / item.interval_km) * 100.0, 1))
    if item.interval_months and item.last_service_date is not None:
        days_done = max(0, (now.date() - item.last_service_date.date()).days)
        progress_pct = max(progress_pct, min(100.0, round(days_done / (item.interval_months * 30.44) * 100.0, 1)))

    return {
        "id": item.id,
        "vin": item.vin,
        "name": item.name,
        "category": item.category,
        "last_service_date": item.last_service_date.isoformat() if item.last_service_date else None,
        "last_service_odometer": item.last_service_odometer,
        "interval_km": item.interval_km,
        "interval_months": item.interval_months,
        "next_due_odometer": item.next_due_odometer,
        "next_due_date": item.next_due_date.isoformat() if item.next_due_date else None,
        "remaining_km": rem_km,
        "remaining_days": rem_days,
        "progress_pct": progress_pct,
        "status": status,
        "notes": item.notes or "",
    }


async def official_logs(session: AsyncSession, vin: str) -> List[MaintenanceLog]:
    stmt = (
        select(MaintenanceLog)
        .join(MaintenanceItem, MaintenanceLog.item_id == MaintenanceItem.id)
        .where(MaintenanceItem.vin == vin, MaintenanceLog.revision_km.is_not(None))
        .order_by(MaintenanceLog.revision_km, MaintenanceLog.service_date)
    )
    return list((await session.execute(stmt)).scalars().all())


async def itv_status(session: AsyncSession, vehicle: Vehicle, today: datetime.date) -> Dict[str, Any]:
    """ITV status: the registration date rules (it counts from it); the "valid until" of the last sticker, if given."""
    item = (await session.execute(
        select(MaintenanceItem).where(MaintenanceItem.vin == vehicle.vin, MaintenanceItem.origin == "itv")
    )).scalars().first()
    last = None
    if item is not None:
        last = (await session.execute(
            select(func.max(MaintenanceLog.service_date)).where(MaintenanceLog.item_id == item.id)
        )).scalar_one_or_none()
    nxt = official.itv_next_due(vehicle.registration_date, last, item.next_due_date if item is not None else None)
    due = nxt["due_date"]
    return {
        "registration_date": vehicle.registration_date.isoformat() if vehicle.registration_date else None,
        "last_date": last.isoformat() if last else None,
        "next_due_date": due.isoformat() if due else None,
        "basis": nxt["basis"],
        "rule": _("La primera a los 4 años de la matriculación; después cada 2 años hasta los 10 y cada año a partir de ahí."),
        **official.itv_status(due, today),
    }
