"""Accounts: the time zone of a manager account (`app_users.timezone`). Idempotent.

The whole server had one zone (`TIMEZONE`): an account in the Canary Islands or in Portugal got its months, days, tariff periods and
schedules one hour off (calculations audit A21). The column holds an IANA name
chosen by the manager in Ajustes → Sistema; a member account uses its manager's.

Existing rows keep it empty, which means «the server's zone»: nothing changes for anybody until they choose.

Revision ID: 0050_account_timezone
Revises: 0049_privacy_version
Create Date: 2026-11-29

"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0050_account_timezone"
down_revision = "0049_privacy_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns("app_users")}
    if "timezone" not in columns:
        op.add_column("app_users", sa.Column("timezone", sa.String(length=64), nullable=True))


def downgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns("app_users")}
    if "timezone" in columns:
        with op.batch_alter_table("app_users") as batch:
            batch.drop_column("timezone")
