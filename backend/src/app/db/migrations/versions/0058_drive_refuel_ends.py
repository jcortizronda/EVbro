"""Drives: the refuels at a trip's first or last odometer go into its fuel spent (`drives.fuel_refuelled_pct`). Idempotent.

A refuel at the pump where a trip started or ended was only counted when its time fell inside the trip. Two cases fell out and the
tank's rise came out as negative litres, which cancelled real ones in every period sum (05-12-2026: 9 trips in 30 days on the
owner's server; a car with 772 km driven with the engine summed +52.5 and −52.5 L and showed 0 l/100 km):
- the trip started with the level read before filling (16-11-2026: 7 % → 46 %, the refuel 7 % → 47 % one minute before the start);
- the trip ended with the level after it, and the refuel was recorded after the trip had closed (07-11-2026: 20 % → 100 %).
At those two odometers the trip's own level now decides (services/trip_detector.py, `refuel_in_trip`). This works the points out
again for every past trip with its tank read at both ends and stores them, with the litres, only where they change. Nothing else.

A frozen copy of the rule, like the other data migrations: a later change to the service must not change what this did.

Revision ID: 0058_drive_refuel_ends
Revises: 0057_accident_reports
Create Date: 2026-12-05
"""
from __future__ import annotations

import datetime
from collections import defaultdict
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0058_drive_refuel_ends"
down_revision = "0057_accident_reports"
branch_labels = None
depends_on = None

WINDOW = datetime.timedelta(days=1)
CLOSE_SLACK = datetime.timedelta(minutes=10)          # a trip closes some minutes after its last reading


def _dt(value: Any) -> datetime.datetime:
    return value if isinstance(value, datetime.datetime) else datetime.datetime.fromisoformat(str(value))


def _belongs(d: Any, r: Any) -> bool:
    start, end, at = _dt(d.start_time), _dt(d.end_time), _dt(r.timestamp)
    in_time = start <= at <= end + CLOSE_SLACK
    if r.odometer is None or d.start_odometer is None or d.end_odometer is None:
        return in_time
    pos, first, last = int(r.odometer), int(d.start_odometer), int(d.end_odometer)
    if first < pos < last:
        return True
    votes = []
    if pos == first and d.start_fuel is not None:
        votes.append(abs(d.start_fuel - r.fuel_before_pct) < abs(d.start_fuel - r.fuel_after_pct))
    if pos == last and d.end_fuel is not None:
        votes.append(abs(d.end_fuel - r.fuel_after_pct) < abs(d.end_fuel - r.fuel_before_pct))
    if votes:
        return any(votes)
    return pos in (first, last) and in_time


def upgrade() -> None:
    bind = op.get_bind()
    tanks = {row.vin: row.fuel_tank_liters for row in bind.execute(sa.text("SELECT vin, fuel_tank_liters FROM vehicles"))}
    refuels = defaultdict(list)
    for r in bind.execute(sa.text(
            "SELECT vin, timestamp, odometer, fuel_before_pct, fuel_after_pct FROM refuels "
            "WHERE fuel_before_pct IS NOT NULL AND fuel_after_pct IS NOT NULL")):
        refuels[r.vin].append(r)
    if not refuels:
        return
    drives = bind.execute(sa.text(
        "SELECT id, vin, start_time, end_time, start_odometer, end_odometer, start_fuel, end_fuel, fuel_refuelled_pct FROM drives "
        "WHERE end_time IS NOT NULL AND start_fuel IS NOT NULL AND end_fuel IS NOT NULL")).fetchall()
    update = sa.text("UPDATE drives SET fuel_refuelled_pct = :points, fuel_used_l = :litres WHERE id = :id")
    for d in drives:
        start, end = _dt(d.start_time), _dt(d.end_time)
        near = [r for r in refuels.get(d.vin, ()) if start - WINDOW <= _dt(r.timestamp) <= end + WINDOW]
        points = round(sum(max(0.0, r.fuel_after_pct - r.fuel_before_pct) for r in near if _belongs(d, r)), 1)
        if points == round(d.fuel_refuelled_pct or 0.0, 1):
            continue
        litres = round(max(0.0, d.start_fuel + points - d.end_fuel) / 100.0 * (tanks.get(d.vin) or 50.0), 2)
        bind.execute(update, {"points": points, "litres": litres, "id": d.id})


def downgrade() -> None:
    pass                                       # the points it stored are the right ones: nothing to undo
