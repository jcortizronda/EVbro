"""Shared position: `share_links`, a link that shows where a car is for a while (services/share_links.py). Idempotent.

Revision ID: 0056_share_links
Revises: 0055_charge_ready
Create Date: 2026-12-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0056_share_links"
down_revision = "0055_charge_ready"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "share_links" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "share_links",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("vin", sa.String(32), sa.ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("until_stop", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("label", sa.String(60), nullable=True),
    )
    op.create_index("ix_share_links_vin", "share_links", ["vin"])
    op.create_index("ix_share_links_token_hash", "share_links", ["token_hash"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_share_links_token_hash", table_name="share_links")
    op.drop_index("ix_share_links_vin", table_name="share_links")
    op.drop_table("share_links")
