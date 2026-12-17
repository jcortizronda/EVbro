"""The car's loan: eight nullable columns `loan_*` on `vehicles` and the table `vehicle_loan_events` (early repayments). Idempotent.

The loan dialog (car sheet → Compra, and Costes) keeps the amount financed, the TIN, the length of the contract in months, the first
payment's day, the monthly payment, the final payment, the opening fee and the linked costs; each early repayment (part of the
capital, or the whole loan) is a row of its own. Costes adds what the loan costs (interest and fees, never the capital) to the
running costs (services/financing.py). Empty for every existing car: not financed.

Revision ID: 0067_vehicle_loan
Revises: 0066_vehicle_permissions
Create Date: 2026-12-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0067_vehicle_loan"
down_revision = "0066_vehicle_permissions"
branch_labels = None
depends_on = None

COLUMNS = (
    ("loan_amount", sa.Float()),
    ("loan_rate_pct", sa.Float()),
    ("loan_months", sa.Integer()),
    ("loan_first_payment", sa.DateTime()),
    ("loan_payment", sa.Float()),
    ("loan_balloon", sa.Float()),
    ("loan_opening_fee", sa.Float()),
    ("loan_linked_costs", sa.Float()),
)


def upgrade() -> None:
    insp = inspect(op.get_bind())
    existing = {c["name"] for c in insp.get_columns("vehicles")}
    for name, kind in COLUMNS:
        if name not in existing:
            op.add_column("vehicles", sa.Column(name, kind, nullable=True))
    if "vehicle_loan_events" not in insp.get_table_names():
        op.create_table(
            "vehicle_loan_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("vin", sa.String(32), sa.ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False),
            sa.Column("date", sa.DateTime(), nullable=False),
            sa.Column("kind", sa.String(10), nullable=False),
            sa.Column("amount", sa.Float(), nullable=True),
            sa.Column("fee", sa.Float(), nullable=False, server_default="0"),
            sa.Column("fee_pct", sa.Float(), nullable=True),
            sa.Column("reduce", sa.String(10), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_vehicle_loan_events_vin", "vehicle_loan_events", ["vin"])


def downgrade() -> None:
    op.drop_index("ix_vehicle_loan_events_vin", table_name="vehicle_loan_events")
    op.drop_table("vehicle_loan_events")
    with op.batch_alter_table("vehicles") as batch:
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
