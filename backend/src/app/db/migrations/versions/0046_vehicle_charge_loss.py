"""Vehicles: `charge_loss_pct`, the share of the grid energy lost while charging (charger, cables, heating). Idempotent.

EVbro only knows what the battery took in (points gained × capacity); the grid gives some 10-15 % more at home. A charge priced
by its geofence's tariff was billed on the battery's kWh, so it came out that much cheaper than the bill (calculations audit A1).
Measuring it per car is not possible with the data at hand (on the owner's server on 28-11-2026 only 2 detected charges had a
meter reading, and they did not agree), so it is a figure the owner sets on the car sheet. It starts at 0 for every car: nothing
stored changes until someone sets it.

Revision ID: 0046_vehicle_charge_loss
Revises: 0045_drive_engine_seen
Create Date: 2026-11-28
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0046_vehicle_charge_loss"
down_revision = "0045_drive_engine_seen"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "charge_loss_pct" not in {c["name"] for c in inspect(op.get_bind()).get_columns("vehicles")}:
        op.add_column("vehicles", sa.Column("charge_loss_pct", sa.Float(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("vehicles", "charge_loss_pct")
