"""Vehicles: the loan's opening fee as a percentage of the amount financed (`loan_opening_fee_pct`, nullable). Idempotent.

The loan window takes the opening fee as a percentage (the usual form) or as a fixed amount, like the early repayment fees; the
choice is kept so the window shows it as it was typed (services/financing.py works out the euros). Empty for every existing loan:
its fee, if any, is the fixed amount in `loan_opening_fee`, as until now.

Revision ID: 0069_loan_opening_fee_pct
Revises: 0068_loan_signed
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0069_loan_opening_fee_pct"
down_revision = "0068_loan_signed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "loan_opening_fee_pct" not in {c["name"] for c in inspect(op.get_bind()).get_columns("vehicles")}:
        op.add_column("vehicles", sa.Column("loan_opening_fee_pct", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("vehicles") as batch:
        batch.drop_column("loan_opening_fee_pct")
