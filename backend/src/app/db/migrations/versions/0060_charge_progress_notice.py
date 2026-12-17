"""Notices: `notification_configs.notify_charge_progress`, the charge's progress on the phone. Idempotent.

While a charge goes on, the phone shows one notice that fills up (a bar the service worker draws) and is refreshed every 5 battery
points, without a sound (owner's request, 05-12-2026). It starts as each account had «Carga iniciada»: an account that switched off
the charging notices does not start receiving updates.

Revision ID: 0060_charge_progress_notice
Revises: 0059_unseen_drive_engine
Create Date: 2026-12-06
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0060_charge_progress_notice"
down_revision = "0059_unseen_drive_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = inspect(op.get_bind())
    if "notify_charge_progress" not in {c["name"] for c in insp.get_columns("notification_configs")}:
        op.add_column("notification_configs", sa.Column("notify_charge_progress", sa.Boolean(), nullable=True))
    # Every row without a value takes the start notice's (on when that one is unset). On a fresh installation the baseline already
    # made the column from the models, and there is nothing to fill.
    op.execute("UPDATE notification_configs SET notify_charge_progress = COALESCE(notify_charge_started, true) "
                "WHERE notify_charge_progress IS NULL")


def downgrade() -> None:
    op.drop_column("notification_configs", "notify_charge_progress")
