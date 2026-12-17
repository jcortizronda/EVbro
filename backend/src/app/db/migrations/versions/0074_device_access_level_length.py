"""Linked accounts: `device_access.level` holds «view_control».

The level «Ver y controlar» (`view_control`, 29-10-2026) has twelve letters and the column held ten. SQLite does not check the
length, so the tests passed; PostgreSQL refused the row («value too long for type character varying(10)») and giving that level
to a linked account answered «the server has a problem» (the owner met it on 14-12-2026).

Revision ID: 0074_device_access_level_length
Revises: 0073_drive_position_fuel
Create Date: 2026-12-14
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0074_device_access_level_length"
down_revision = "0073_drive_position_fuel"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("device_access") as batch:
        batch.alter_column("level", type_=sa.String(length=20), existing_type=sa.String(length=10), existing_nullable=False)


def downgrade() -> None:
    # the narrow column cannot hold `view_control`: those links keep what they can see and lose the control
    op.execute("UPDATE device_access SET level = 'view' WHERE length(level) > 10")
    with op.batch_alter_table("device_access") as batch:
        batch.alter_column("level", type_=sa.String(length=10), existing_type=sa.String(length=20), existing_nullable=False)
