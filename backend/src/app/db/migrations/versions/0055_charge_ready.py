"""«Batería a una hora»: `charge_plans.ready_by_min`, `ready_pct` and `ready_power_kw`, what the charge window is worked out from
(services/charge_ready.py). Idempotent.

Past rows stay NULL: their schedule is an ordinary one, exactly as before.

Revision ID: 0055_charge_ready
Revises: 0054_schedule_actions
Create Date: 2026-12-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0055_charge_ready"
down_revision = "0054_schedule_actions"
branch_labels = None
depends_on = None

_COLUMNS = (("ready_by_min", sa.Integer()), ("ready_pct", sa.Integer()), ("ready_power_kw", sa.Float()))


def upgrade() -> None:
    have = {c["name"] for c in inspect(op.get_bind()).get_columns("charge_plans")}
    for name, kind in _COLUMNS:
        if name not in have:
            op.add_column("charge_plans", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _kind in reversed(_COLUMNS):
        op.drop_column("charge_plans", name)
