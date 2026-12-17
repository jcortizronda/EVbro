"""Climate schedules: `changed_at`, when the timetable last became what it is (its time, its days, or switched on).

A schedule whose time passed with this server not running is reported as not sent (services/climate_schedule.py). The check only
knew when the schedule was created: on 09-12-2026 a user switched one off minutes before its time and on again that evening, after
a restart of the server, and was told that it had not been sent because the server was not running at 06:15. It was running; the
schedule was off. With this column a change made after today's time is not a missed send.

Revision ID: 0072_climate_schedule_changed_at
Revises: 0071_ready_power_auto
Create Date: 2026-12-13
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0072_climate_schedule_changed_at"
down_revision = "0071_ready_power_auto"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "changed_at" not in {c["name"] for c in inspect(op.get_bind()).get_columns("climate_schedules")}:
        op.add_column("climate_schedules", sa.Column("changed_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("climate_schedules") as batch:
        batch.drop_column("changed_at")
