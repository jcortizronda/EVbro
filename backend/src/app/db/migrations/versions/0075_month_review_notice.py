"""Notices: `notification_configs.notify_month_review`, «Tu mes» of the month before is ready (on the 1st). Idempotent.

Every account starts with it on: a notice once a month that the cards of the month just ended are there (owner's request,
14-12-2026). It is switched off in Ajustes → Avisos like the others.

Revision ID: 0075_month_review_notice
Revises: 0074_device_access_level_length
Create Date: 2026-12-14
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0075_month_review_notice"
down_revision = "0074_device_access_level_length"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = inspect(op.get_bind())
    if "notify_month_review" not in {c["name"] for c in insp.get_columns("notification_configs")}:
        op.add_column("notification_configs", sa.Column("notify_month_review", sa.Boolean(), nullable=True))
    op.execute("UPDATE notification_configs SET notify_month_review = true WHERE notify_month_review IS NULL")


def downgrade() -> None:
    op.drop_column("notification_configs", "notify_month_review")
