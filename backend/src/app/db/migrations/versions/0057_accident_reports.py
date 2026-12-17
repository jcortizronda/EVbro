"""Accident statement («parte amistoso»): `accident_reports`, `accident_photos` and `accident_profiles`
(services/accident_reports.py). Idempotent.

Revision ID: 0057_accident_reports
Revises: 0056_share_links
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0057_accident_reports"
down_revision = "0056_share_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    if "accident_reports" not in tables:
        op.create_table(
            "accident_reports",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("vin", sa.String(32), sa.ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("status", sa.String(10), nullable=False, server_default="draft"),
            sa.Column("data", sa.Text(), nullable=True),
            sa.Column("signatures", sa.Text(), nullable=True),
            sa.Column("invite_token_hash", sa.String(64), nullable=True),
            sa.Column("invite_created_at", sa.DateTime(), nullable=True),
            sa.Column("invite_expires_at", sa.DateTime(), nullable=True),
            sa.Column("invite_ended_at", sa.DateTime(), nullable=True),
            sa.Column("other_side_ready", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("done_at", sa.DateTime(), nullable=True),
            sa.Column("document_id", sa.Integer(), sa.ForeignKey("vehicle_documents.id", ondelete="SET NULL"), nullable=True),
        )
        op.create_index("ix_accident_reports_vin", "accident_reports", ["vin"])
        op.create_index("ix_accident_reports_invite_token_hash", "accident_reports", ["invite_token_hash"], unique=True)
    if "accident_photos" not in tables:
        op.create_table(
            "accident_photos",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("report_id", sa.Integer(), sa.ForeignKey("accident_reports.id", ondelete="CASCADE"), nullable=False),
            sa.Column("vin", sa.String(32), sa.ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False),
            sa.Column("content_type", sa.String(20), nullable=False),
            sa.Column("size", sa.Integer(), nullable=False),
            sa.Column("data", sa.Text(), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_accident_photos_report_id", "accident_photos", ["report_id"])
        op.create_index("ix_accident_photos_vin", "accident_photos", ["vin"])
    if "accident_profiles" not in tables:
        op.create_table(
            "accident_profiles",
            sa.Column("vin", sa.String(32), sa.ForeignKey("vehicles.vin", ondelete="CASCADE"), primary_key=True),
            sa.Column("data", sa.Text(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("accident_profiles")
    op.drop_index("ix_accident_photos_vin", table_name="accident_photos")
    op.drop_index("ix_accident_photos_report_id", table_name="accident_photos")
    op.drop_table("accident_photos")
    op.drop_index("ix_accident_reports_invite_token_hash", table_name="accident_reports")
    op.drop_index("ix_accident_reports_vin", table_name="accident_reports")
    op.drop_table("accident_reports")
