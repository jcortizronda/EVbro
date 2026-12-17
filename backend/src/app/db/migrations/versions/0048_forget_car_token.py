"""Vehicles: `car_token` is no longer kept. Idempotent.

The cloud's list of cars carries a per-car token (`carToken`, or the T-box serial) that EVbro stored when it registered a car and
never read again: orders are signed with the account's session, and opening the car asks for the PIN. It went out in the account
exports until 29-11-2026 (security audit B7). Not storing what is not used is safer than guarding it: the code stops writing it and
this empties what was there. The column stays, so that rolling back to an older image does not break; dropping it is for a later
revision. `tuserid` is empty on every car (it lives in the account's session), so there is nothing to clear there.

Revision ID: 0048_forget_car_token
Revises: 0047_inactive_ebro_accounts
Create Date: 2026-11-29
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import inspect, text

revision = "0048_forget_car_token"
down_revision = "0047_inactive_ebro_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if "car_token" in {c["name"] for c in inspect(conn).get_columns("vehicles")}:
        conn.execute(text("UPDATE vehicles SET car_token = NULL WHERE car_token IS NOT NULL"))


def downgrade() -> None:
    pass                                             # a forgotten token does not come back (the next sign-in would not bring it either)
