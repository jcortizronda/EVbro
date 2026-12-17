"""Drives: `engine_seen`, whether the petrol engine ran at some point of the trip. Idempotent.

A trip counted as electric when its tank gauge did not drop a point, but one point is 0.6–0.7 L: an engine that ran a few km left
the gauge where it was, recharged the battery on the way, and the trip pulled the electric consumption down (calculations audit
A5). On the owner's server on 28-11-2026, 37 of 240 «electric» trips had a reading with the engine on; they averaged 17.5 kWh/100 km
against 19.3 for the rest. Past trips are filled in from their own readings: a reading inside the trip with `engineState = 1`,
or an EV odometer that moved 2 km less than the total. Nothing stored is changed, a column is added.

Revision ID: 0045_drive_engine_seen
Revises: 0044_vin_date_indexes
Create Date: 2026-11-28
"""
from __future__ import annotations

import datetime
import json
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0045_drive_engine_seen"
down_revision = "0044_vin_date_indexes"
branch_labels = None
depends_on = None


def _engine_on(raw: Any) -> bool:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return False
    return isinstance(raw, dict) and str(raw.get("engineState", "")).strip() in ("1", "1.0")


def _as_datetime(value: Any) -> datetime.datetime:
    return value if isinstance(value, datetime.datetime) else datetime.datetime.fromisoformat(str(value))


def upgrade() -> None:
    bind = op.get_bind()
    if "engine_seen" not in {c["name"] for c in inspect(bind).get_columns("drives")}:
        op.add_column("drives", sa.Column("engine_seen", sa.Boolean(), nullable=True))
    as_param = (lambda dt: dt.strftime("%Y-%m-%d %H:%M:%S")) if bind.dialect.name == "sqlite" else (lambda dt: dt)
    drives = bind.execute(sa.text(
        "SELECT id, vin, start_time, end_time, distance_km, start_ev_odometer, end_ev_odometer FROM drives "
        "WHERE end_time IS NOT NULL AND engine_seen IS NULL")).fetchall()
    readings = sa.text("SELECT raw_data FROM telemetry_snapshots WHERE vin = :vin AND timestamp >= :start AND timestamp <= :end")
    for d in drives:
        seen = (d.start_ev_odometer is not None and d.end_ev_odometer is not None and d.distance_km is not None
                and d.distance_km - (d.end_ev_odometer - d.start_ev_odometer) >= 2.0)
        if not seen:
            rows = bind.execute(readings, {"vin": d.vin, "start": as_param(_as_datetime(d.start_time)),
                                           "end": as_param(_as_datetime(d.end_time))}).fetchall()
            seen = any(_engine_on(r.raw_data) for r in rows)
        bind.execute(sa.text("UPDATE drives SET engine_seen = :seen WHERE id = :id"), {"seen": seen, "id": d.id})


def downgrade() -> None:
    op.drop_column("drives", "engine_seen")
