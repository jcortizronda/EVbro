"""Fuel discounts: `fuel_discounts`, the brand discounts of a manager's space (services/fuel_discounts.py). Idempotent.

Each one is a brand and an amount (cents per litre or a percentage); the station lists and the price of a detected refuel use the
price it leaves (owner's request, 07-12-2026).

Revision ID: 0061_fuel_discounts
Revises: 0060_charge_progress_notice
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0061_fuel_discounts"
down_revision = "0060_charge_progress_notice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "fuel_discounts" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "fuel_discounts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("brand", sa.String(60), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("label", sa.String(60), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_fuel_discounts_owner_id", "fuel_discounts", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_fuel_discounts_owner_id", table_name="fuel_discounts")
    op.drop_table("fuel_discounts")
