"""Trip points: `engine_on`, whether the petrol engine was running at each point of a drive.

The chart of a trip (Viajes → «Ver trazado») marks when the petrol engine was on (15-12-2026). The reading of that minute says so
(`engineState`), but readings are deleted after a while (90 days by default). From now on the point keeps it; the points there are
stay empty and the route takes it from the reading while it exists.

Revision ID: 0077_drive_position_engine
Revises: 0076_car_timers
Create Date: 2026-12-15
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0077_drive_position_engine"
down_revision = "0076_car_timers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "engine_on" not in {c["name"] for c in inspect(op.get_bind()).get_columns("drive_positions")}:
        op.add_column("drive_positions", sa.Column("engine_on", sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("drive_positions") as batch:
        batch.drop_column("engine_on")
