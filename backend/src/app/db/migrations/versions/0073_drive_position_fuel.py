"""Trip points: `fuel_pct`, the fuel level at each point of a drive.

The window of a trip's route draws how the battery, the fuel and the speed went along it (13-12-2026). A point kept its battery and
its speed but not the fuel, which was only in the reading of that minute, and readings are deleted after a while (90 days by
default). From now on the point keeps it; the points there are stay empty and the route takes it from the reading while it exists.

Revision ID: 0073_drive_position_fuel
Revises: 0072_climate_schedule_changed_at
Create Date: 2026-12-13
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0073_drive_position_fuel"
down_revision = "0072_climate_schedule_changed_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "fuel_pct" not in {c["name"] for c in inspect(op.get_bind()).get_columns("drive_positions")}:
        op.add_column("drive_positions", sa.Column("fuel_pct", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("drive_positions") as batch:
        batch.drop_column("fuel_pct")
