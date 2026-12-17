"""Charge plans: the battery of «Batería a una hora» and the battery target become one figure. Data only; idempotent.

Since 10-12-2026 moving the target slider changes the battery of «Batería a una hora» and the other way round
(services/charge_manager.py). Until then each was kept apart and, while «Batería a una hora» was active, the lower one paused the
charge, so a plan could hold two different figures. This leaves one: with «Batería a una hora» active, the one that paused the
charge (the lower); without it, the target (the other only filled the form).

Revision ID: 0070_ready_target_linked
Revises: 0069_loan_opening_fee_pct
Create Date: 2026-12-10
"""
from __future__ import annotations

from alembic import op

revision = "0070_ready_target_linked"
down_revision = "0069_loan_opening_fee_pct"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # active: the battery that actually paused the charge (the lower of the two) for both
    op.execute(
        "UPDATE charge_plans SET target_pct = CASE WHEN ready_pct < COALESCE(target_pct, 100) THEN ready_pct "
        "ELSE COALESCE(target_pct, 100) END "
        "WHERE sched_enabled AND ready_by_min IS NOT NULL AND ready_pct IS NOT NULL")
    op.execute(
        "UPDATE charge_plans SET ready_pct = target_pct "
        "WHERE ready_pct IS NOT NULL AND target_pct IS NOT NULL AND ready_pct <> target_pct")


def downgrade() -> None:
    pass        # the two figures were the same after the upgrade: nothing to split again
