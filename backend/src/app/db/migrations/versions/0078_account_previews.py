"""Accounts: `previews`, the preview features the administrator turned on for a manager account. Idempotent.

Functions not yet open to everybody (app/previews.py; the first one, reading the car through a Bluetooth OBD adapter) are shown
only to the manager accounts the administrator chooses in the admin console, and to their member accounts. Existing rows get an
empty list: nobody sees any preview until the administrator turns it on.

Revision ID: 0078_account_previews
Revises: 0077_drive_position_engine
Create Date: 2026-12-15
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0078_account_previews"
down_revision = "0077_drive_position_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "previews" not in {c["name"] for c in inspect(op.get_bind()).get_columns("app_users")}:
        op.add_column("app_users", sa.Column("previews", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    if "previews" in {c["name"] for c in inspect(op.get_bind()).get_columns("app_users")}:
        with op.batch_alter_table("app_users") as batch:
            batch.drop_column("previews")
