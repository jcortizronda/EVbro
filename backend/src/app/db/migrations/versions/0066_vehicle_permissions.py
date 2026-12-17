"""Vehicles: the permissions the brand's cloud denies each car (`denied_permissions`, `permissions_at`, both nullable). Idempotent.

`queryVehicleAuthority` lists, per account and car, which functions the cloud lets the app use (state 1) and which it does not
(state 0). The official app hides the controls whose permission is denied and builds the quick heating order with only the
parts the car has (core/permissions.py). EVbro keeps the denied ids of each car, read at most once a day; empty until the first
read, which means «unknown»: everything is shown and sent as before.

Revision ID: 0066_vehicle_permissions
Revises: 0065_account_channel
Create Date: 2026-12-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0066_vehicle_permissions"
down_revision = "0065_account_channel"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns("vehicles")}
    if "denied_permissions" not in columns:
        op.add_column("vehicles", sa.Column("denied_permissions", sa.JSON(), nullable=True))
    if "permissions_at" not in columns:
        op.add_column("vehicles", sa.Column("permissions_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("vehicles") as batch:
        batch.drop_column("permissions_at")
        batch.drop_column("denied_permissions")
