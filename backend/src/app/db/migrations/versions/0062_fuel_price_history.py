"""Fuel price history: `fuel_zone_days` (a fuel's price in a zone, every day) and `fuel_station_days` (a station's, only near the
server's cars). services/fuel_history.py writes them once a day (owner's request, 07-12-2026). Idempotent.

Revision ID: 0062_fuel_price_history
Revises: 0061_fuel_discounts
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0062_fuel_price_history"
down_revision = "0061_fuel_discounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    if "fuel_zone_days" not in tables:
        op.create_table(
            "fuel_zone_days",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("country", sa.String(2), nullable=False),
            sa.Column("zone", sa.String(60), nullable=False),
            sa.Column("fuel", sa.String(10), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("low", sa.Float(), nullable=False),
            sa.Column("median", sa.Float(), nullable=False),
            sa.Column("stations", sa.Integer(), nullable=False),
            sa.UniqueConstraint("country", "zone", "fuel", "day", name="uq_fuel_zone_days"),
        )
    if "fuel_station_days" not in tables:
        op.create_table(
            "fuel_station_days",
            sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
            sa.Column("station_id", sa.String(40), nullable=False),
            sa.Column("fuel", sa.String(10), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("price", sa.Float(), nullable=False),
            sa.UniqueConstraint("station_id", "fuel", "day", name="uq_fuel_station_days"),
        )
        op.create_index("ix_fuel_station_days_station_day", "fuel_station_days", ["station_id", "day"])


def downgrade() -> None:
    op.drop_index("ix_fuel_station_days_station_day", table_name="fuel_station_days")
    op.drop_table("fuel_station_days")
    op.drop_table("fuel_zone_days")
