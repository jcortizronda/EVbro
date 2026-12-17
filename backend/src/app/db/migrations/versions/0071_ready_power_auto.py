"""Charge plans: `ready_power_auto`, «Batería a una hora» with the power of the car's own charges.

Since 11-12-2026 the power the window is worked out with is, unless the user types one, the slowest of the car's last charges at
the place where it is, looked up again each time it is plugged in (services/charge_ready.py). Until then the figure was kept from
the day the plan was saved: on 11-12-2026 an S800 saved at 2.5 kW charged at 3.3 kW and was full 1 h 27 min early, and an S700
saved at 2.5 kW charged at 2.1 kW and was two points short. The plans there are become automatic: the form filled the field with
the suggestion, so a typed figure cannot be told from an accepted one; the user can type it again.

Revision ID: 0071_ready_power_auto
Revises: 0070_ready_target_linked
Create Date: 2026-12-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0071_ready_power_auto"
down_revision = "0070_ready_target_linked"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "ready_power_auto" not in {c["name"] for c in inspect(op.get_bind()).get_columns("charge_plans")}:
        op.add_column("charge_plans", sa.Column("ready_power_auto", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade() -> None:
    with op.batch_alter_table("charge_plans") as batch:
        batch.drop_column("ready_power_auto")
