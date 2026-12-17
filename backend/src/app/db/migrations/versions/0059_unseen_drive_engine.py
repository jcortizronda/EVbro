"""Drives: a trip whose EV odometer moved 2 km or more less than its km gets `engine_seen`, as a trip that closes does. Idempotent.

When a trip closes, EVbro marks the engine as seen if the car's EV odometer (it only counts km with the engine off) moved at least
2 km less than the total one (calculations audit A5). The trips EVbro did not see (built from the readings before and after,
`unseen`) skipped that check, so a trip of 7 km with 1 EV km and the battery rising 2 points counted as electric and entered the
electric consumption (05-12-2026: 19 unseen trips and 1 other on the owner's server). This sets the flag where the odometers say so.
Nothing else: the battery, the litres and the km stay as they are.

A frozen copy of the rule, like the other data migrations.

Revision ID: 0059_unseen_drive_engine
Revises: 0058_drive_refuel_ends
Create Date: 2026-12-05
"""
from __future__ import annotations

from alembic import op

revision = "0059_unseen_drive_engine"
down_revision = "0058_drive_refuel_ends"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE drives SET engine_seen = true "
        "WHERE end_time IS NOT NULL AND (engine_seen IS NULL OR engine_seen = false) "
        "AND start_ev_odometer IS NOT NULL AND end_ev_odometer IS NOT NULL AND distance_km IS NOT NULL "
        "AND end_ev_odometer >= start_ev_odometer AND distance_km - (end_ev_odometer - start_ev_odometer) >= 2"
    )


def downgrade() -> None:
    """Nothing to undo: the flag says what the odometers already said."""
