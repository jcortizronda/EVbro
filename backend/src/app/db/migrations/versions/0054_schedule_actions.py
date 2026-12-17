"""Scheduled comfort: `climate_schedules.actions`, what a schedule switches on (the climate, the steering wheel, the seats, or
«calentar todo»), as comma-separated command keys. Idempotent.

Until now every schedule sent the climate order; past rows stay NULL and keep doing exactly that (services/climate_schedule.py).

Revision ID: 0054_schedule_actions
Revises: 0053_charge_cost_typed
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0054_schedule_actions"
down_revision = "0053_charge_cost_typed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "actions" not in {c["name"] for c in inspect(op.get_bind()).get_columns("climate_schedules")}:
        op.add_column("climate_schedules", sa.Column("actions", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("climate_schedules", "actions")
