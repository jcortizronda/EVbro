"""Accounts: which version of the privacy notice was accepted, and when a member account saw whose account it is. Idempotent.

`app_users.privacy_accepted_at` had a date but not which text was accepted, and managers created by the administrator and member
accounts never accepted anything (legal audit P-2). `privacy_version` keeps `services/legal_notice.LEGAL_VERSION` at the moment of
accepting; the app asks again, once, whoever has none or an older one. `shared_notice_at` is when a member account acknowledged the
screen that says whose account it is, what its manager sees and that the car's position and trips are recorded (P-3).

Existing rows keep `privacy_version` empty: the accounts that registered before were shown an earlier text, so they are asked once.

Revision ID: 0049_privacy_version
Revises: 0048_forget_car_token
Create Date: 2026-11-29

"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0049_privacy_version"
down_revision = "0048_forget_car_token"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns("app_users")}
    if "privacy_version" not in columns:
        op.add_column("app_users", sa.Column("privacy_version", sa.String(length=20), nullable=True))
    if "shared_notice_at" not in columns:
        op.add_column("app_users", sa.Column("shared_notice_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns("app_users")}
    with op.batch_alter_table("app_users") as batch:
        if "shared_notice_at" in columns:
            batch.drop_column("shared_notice_at")
        if "privacy_version" in columns:
            batch.drop_column("privacy_version")
