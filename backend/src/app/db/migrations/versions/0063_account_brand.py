"""Ebro accounts: `ebro_accounts.brand`, the brand of the Chery platform each account belongs to (core/brands.py). Idempotent.

First step of opening EVbro to the other brands of the same platform (Omoda/Jaecoo and Chery, owner's decision of 07-12-2026). Every
existing account is an Ebro one and keeps working exactly as before; no account can take another brand while EXTRA_BRANDS_ENABLED is
off.

Revision ID: 0063_account_brand
Revises: 0062_fuel_price_history
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0063_account_brand"
down_revision = "0062_fuel_price_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = inspect(op.get_bind())
    if "brand" not in {c["name"] for c in insp.get_columns("ebro_accounts")}:
        # The server default fills the existing rows in the same statement, so the column can be NOT NULL from the start
        op.add_column("ebro_accounts", sa.Column("brand", sa.String(32), nullable=False, server_default="ebro"))
    op.execute("UPDATE ebro_accounts SET brand = 'ebro' WHERE brand IS NULL OR brand = ''")


def downgrade() -> None:
    op.drop_column("ebro_accounts", "brand")
