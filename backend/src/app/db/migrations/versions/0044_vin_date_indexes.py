"""Composite indexes (vin, date) on the history tables. Idempotent.

Almost every read of these tables is «this car, ordered by date, the latest N» (timeline, charge and trip lists, the readings after a
restart). With one index on `vin` and another on the date, PostgreSQL has to combine them; one on both gives the rows directly
(performance audit of 27-11-2026, B5). The single-column indexes stay: other queries use them.

Revision ID: 0044_vin_date_indexes
Revises: 0043_mqtt_open_commands
Create Date: 2026-11-28
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import inspect

revision = "0044_vin_date_indexes"
down_revision = "0043_mqtt_open_commands"
branch_labels = None
depends_on = None

INDEXES = (("telemetry_snapshots", "timestamp"), ("drives", "start_time"), ("charging_sessions", "start_time"),
           ("geofence_events", "timestamp"), ("refuels", "timestamp"), ("expenses", "date"))


def upgrade() -> None:
    insp = inspect(op.get_bind())
    for table, column in INDEXES:
        name = f"ix_{table}_vin_{column}"
        if name not in {i["name"] for i in insp.get_indexes(table)}:
            op.create_index(name, table, ["vin", column])


def downgrade() -> None:
    for table, column in INDEXES:
        op.drop_index(f"ix_{table}_vin_{column}", table_name=table)
