"""Vehicles: the loan's signing date (`loan_signed`, nullable). Idempotent.

The day the money was paid out. Signed before the first regular period (the first payment's day one month earlier), the days up to
it are charged as interest on their own; signed later, the first payment's interest covers only the days since the signing
(services/financing.py). Empty for every existing loan: as until now, the money counts from one month before the first payment, and
the first period has no interest of its own.

Revision ID: 0068_loan_signed
Revises: 0067_vehicle_loan
Create Date: 2026-12-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0068_loan_signed"
down_revision = "0067_vehicle_loan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "loan_signed" not in {c["name"] for c in inspect(op.get_bind()).get_columns("vehicles")}:
        op.add_column("vehicles", sa.Column("loan_signed", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("vehicles") as batch:
        batch.drop_column("loan_signed")
