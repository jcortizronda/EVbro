"""«Avísame» timers: `car_timers`, a notice some time after the car was parked or a charge began. Idempotent.

Owner's request (14-12-2026): from Inicio («Aparcado sobre las 14:30») and Carga («Cargando desde las 13:10») a person asks to be told
when some time has passed (a blue zone, a charger with a time limit). The row belongs to that account; services/car_timers.py rings it
and ends it on its own when the car moves or the charge ends.

Revision ID: 0076_car_timers
Revises: 0075_month_review_notice
Create Date: 2026-12-15
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0076_car_timers"
down_revision = "0075_month_review_notice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "car_timers" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "car_timers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("vin", sa.String(32), sa.ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("anchor_at", sa.DateTime(), nullable=False),
        sa.Column("due_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("fired_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("cancel_reason", sa.String(16), nullable=True),
    )
    op.create_index("ix_car_timers_vin_user", "car_timers", ["vin", "user_id"])
    op.create_index("ix_car_timers_due_at", "car_timers", ["due_at"])


def downgrade() -> None:
    op.drop_index("ix_car_timers_due_at", table_name="car_timers")
    op.drop_index("ix_car_timers_vin_user", table_name="car_timers")
    op.drop_table("car_timers")
