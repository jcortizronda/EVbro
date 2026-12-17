"""Addresses: the answers of the outside geocoder survive a restart (`geocode_cache`, services/geocoder.py). Idempotent.

Until now they were kept only in memory (audit of 27-11-2026, item 48): every deploy asked again for the same streets, at one
request per second on the public service. One row per provider and rounded point, with the short address (NULL: «nothing there»)
and the day it was asked; nothing of an account. Starts empty: the first deploy asks as before and fills it.

Revision ID: 0051_geocode_cache
Revises: 0050_account_timezone
Create Date: 2026-11-30

"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0051_geocode_cache"
down_revision = "0050_account_timezone"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "geocode_cache" in inspect(op.get_bind()).get_table_names():
        return                                    # a database built from the models already has it, and there is nothing to fill in
    op.create_table(
        "geocode_cache",
        sa.Column("provider", sa.String(255), primary_key=True),
        sa.Column("decimals", sa.Integer(), primary_key=True),
        sa.Column("lat_steps", sa.Integer(), primary_key=True),
        sa.Column("lon_steps", sa.Integer(), primary_key=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("fetched_on", sa.Date(), nullable=False),
    )
    op.create_index("ix_geocode_cache_fetched_on", "geocode_cache", ["fetched_on"])


def downgrade() -> None:
    if "geocode_cache" in inspect(op.get_bind()).get_table_names():
        op.drop_index("ix_geocode_cache_fetched_on", table_name="geocode_cache")
        op.drop_table("geocode_cache")
