"""Cloud accounts: the channel and country their cloud gave in its `defaultEnv` (`channel_id`, `country_id`, both nullable).
Idempotent.

Phase 3 of opening EVbro to the other brands of the same platform: the Chery app takes its channel and country from the cloud's
`defaultEnv`, not from its own settings, and EVbro does the same when a Chery account is connected (core/default_env.py,
services/cloud_brand.py). Every existing account (Ebro, Omoda/Jaecoo) keeps both empty and works exactly as before: their brand
records hold those values.

Revision ID: 0065_account_channel
Revises: 0064_account_login_type
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0065_account_channel"
down_revision = "0064_account_login_type"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns("ebro_accounts")}
    if "channel_id" not in columns:
        op.add_column("ebro_accounts", sa.Column("channel_id", sa.String(8), nullable=True))
    if "country_id" not in columns:
        op.add_column("ebro_accounts", sa.Column("country_id", sa.String(8), nullable=True))


def downgrade() -> None:
    # The code of 0064 cannot build the context of an account whose brand needs these values (Chery): such an account is left
    # switched off, without its PIN or session, as «Desconectar» leaves an account (its manager connects it again)
    op.execute("UPDATE ebro_accounts SET is_active = false, pin = NULL, token_data = NULL WHERE channel_id IS NOT NULL")
    with op.batch_alter_table("ebro_accounts") as batch:
        batch.drop_column("country_id")
        batch.drop_column("channel_id")
