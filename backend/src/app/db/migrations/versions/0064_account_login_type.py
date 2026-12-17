"""Cloud accounts: what each one signs in with (`login_type`: phone | email) and, for an e-mail one, its e-mail encrypted
(`email`, `enc:v1:` like the phone) with its blind index (`email_index`, unique). Idempotent.

Phase 2 of opening EVbro to the other brands of the same platform: the Omoda/Jaecoo app also signs in by e-mail. Every existing
account is a phone one and keeps working exactly as before; no account can take another brand while EXTRA_BRANDS_ENABLED is off.

Revision ID: 0064_account_login_type
Revises: 0063_account_brand
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0064_account_login_type"
down_revision = "0063_account_brand"
branch_labels = None
depends_on = None

EMAIL_UNIQUE = "ix_ebro_accounts_email_index"


def upgrade() -> None:
    insp = inspect(op.get_bind())
    columns = {c["name"] for c in insp.get_columns("ebro_accounts")}
    if "login_type" not in columns:
        # The server default fills the existing rows in the same statement, so the column can be NOT NULL from the start
        op.add_column("ebro_accounts", sa.Column("login_type", sa.String(8), nullable=False, server_default="phone"))
    if "email" not in columns:
        op.add_column("ebro_accounts", sa.Column("email", sa.Text(), nullable=True))
    if "email_index" not in columns:
        op.add_column("ebro_accounts", sa.Column("email_index", sa.String(64), nullable=True))
    if EMAIL_UNIQUE not in {i["name"] for i in inspect(op.get_bind()).get_indexes("ebro_accounts")}:
        op.create_index(EMAIL_UNIQUE, "ebro_accounts", ["email_index"], unique=True)
    op.execute("UPDATE ebro_accounts SET login_type = 'phone' WHERE login_type IS NULL OR login_type = ''")


def downgrade() -> None:
    # The code of 0063 only knows phone accounts: an e-mail one is left switched off, without its PIN or session, as «Desconectar»
    # leaves an account (its manager connects it again)
    op.execute("UPDATE ebro_accounts SET is_active = false, pin = NULL, token_data = NULL WHERE login_type = 'email'")
    op.drop_index(EMAIL_UNIQUE, table_name="ebro_accounts")
    with op.batch_alter_table("ebro_accounts") as batch:
        batch.drop_column("email_index")
        batch.drop_column("email")
        batch.drop_column("login_type")
