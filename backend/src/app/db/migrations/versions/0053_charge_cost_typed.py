"""Charges: `cost_typed`, what the user typed when pricing a charge by hand: its total («total») or its price per kWh («price»).
Idempotent.

Both were stored alike (`cost_mode = "manual"`, `charge_cost` and `effective_cost_per_kwh`), so a new battery capacity on the car
sheet recomputed the cost of every charge from its €/kWh, and a total typed from the invoice changed with it (data review of
01-12-2026, D8: 5.00 € became 8.95 € when 19.27 kWh became 34.5). Now a typed total never changes; a typed price still follows
the energy. Past rows stay NULL: nothing tells which of the two they were, and they keep the behaviour they had.

Revision ID: 0053_charge_cost_typed
Revises: 0052_ebro_phone_and_sessions
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0053_charge_cost_typed"
down_revision = "0052_ebro_phone_and_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "cost_typed" not in {c["name"] for c in inspect(op.get_bind()).get_columns("charging_sessions")}:
        op.add_column("charging_sessions", sa.Column("cost_typed", sa.String(8), nullable=True))


def downgrade() -> None:
    op.drop_column("charging_sessions", "cost_typed")
