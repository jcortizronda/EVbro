"""Ebro accounts: the phone encrypted, with a blind index to find it, and the time of the stored session. Idempotent.

Legal audit of 27-11-2026, P-17 and P-4 (item 35 of the list):

  * `phone` was kept in clear (VARCHAR, unique, the key a reconnection finds the account by). It becomes TEXT holding the number
    encrypted like the password (`ebro_accounts.phone` as associated data), and `phone_index` (unique) holds an HMAC of area code +
    number (`models.phone_index_of`) with a key derived from the encryption key for that purpose only: the account is found and kept
    unique by it without the number in clear. A key rotation recomputes it (db/key_rotation.py, BLIND_INDEXES).
  * `token_saved_at`: when the session kept in `token_data` was obtained or renewed. The live session files moved to memory
    (services/ebro_sessions.py, session_store.py) and are rebuilt from the database at every start; this is the age they get back.
    It starts empty (`last_login` stands in for it); the old session files of the data volume are taken into the database, and deleted,
    by the start-up step of session_store.py, not here: deleting files inside a transaction that may still roll back is not safe.

Rows are read raw and written raw: a phone already encrypted is left as it is (only its index is filled in when missing), so running it
again changes nothing. A phone no key opens is left as it is, without an index, and said in the log (the server's key is wrong: nothing
else would work either). It needs the encryption key, like 0019: `ENCRYPTION_KEY` or `DATA_DIR/secret.key`.

Downgrade (to go back to the code of 0051): every phone decrypted back into a VARCHAR(64) with its unique index, `phone_index` and
`token_saved_at` dropped. It refuses, changing nothing, when a phone cannot be decrypted (the wrong key) or when two accounts share a
number under different area codes (allowed since this revision, impossible before). The sessions stay in `token_data`, where the code of
0051 seeds its files from when they are missing.

Revision ID: 0052_ebro_phone_and_sessions
Revises: 0051_geocode_cache
Create Date: 2026-11-30
"""
from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

revision = "0052_ebro_phone_and_sessions"
down_revision = "0051_geocode_cache"
branch_labels = None
depends_on = None

_LOGGER = logging.getLogger("app.db.migrations.0052")
PHONE_CONTEXT = "ebro_accounts.phone"
OLD_UNIQUE = "ix_ebro_accounts_phone"
NEW_UNIQUE = "ix_ebro_accounts_phone_index"


def _shape(conn):
    insp = inspect(conn)
    if "ebro_accounts" not in insp.get_table_names():
        return None, None
    columns = {c["name"]: c for c in insp.get_columns("ebro_accounts")}
    indexes = {i["name"] for i in insp.get_indexes("ebro_accounts")}
    return columns, indexes


def upgrade() -> None:
    conn = op.get_bind()
    columns, indexes = _shape(conn)
    if columns is None:
        return
    with op.batch_alter_table("ebro_accounts") as batch:
        if OLD_UNIQUE in indexes:
            batch.drop_index(OLD_UNIQUE)
        if "phone_index" not in columns:
            batch.add_column(sa.Column("phone_index", sa.String(length=64), nullable=True))
        if "token_saved_at" not in columns:
            batch.add_column(sa.Column("token_saved_at", sa.DateTime(), nullable=True))
        if not isinstance(columns["phone"]["type"], sa.Text):
            batch.alter_column("phone", type_=sa.Text(), existing_type=sa.String(length=64), existing_nullable=False)

    from app.db.models import phone_index_of
    from app.security import crypto

    encrypted = indexed = unreadable = 0
    rows = conn.execute(text("SELECT id, phone, area_code, phone_index FROM ebro_accounts")).all()
    for account_id, phone, area_code, index in rows:
        if phone is None:
            continue
        if crypto.is_encrypted(phone):
            try:
                plain = crypto.decrypt(phone, PHONE_CONTEXT)
            except crypto.DecryptionError:
                unreadable += 1
                _LOGGER.warning("ebro_accounts id=%s: its phone does not open with the current key; left as it is, without an index",
                                account_id)
                continue
            stored = phone
        else:
            plain = phone
            stored = crypto.encrypt(phone, PHONE_CONTEXT)
            encrypted += 1
        wanted = phone_index_of(area_code, plain)
        if stored != phone or wanted != index:
            conn.execute(text("UPDATE ebro_accounts SET phone = :phone, phone_index = :idx WHERE id = :id"),
                         {"phone": stored, "idx": wanted, "id": account_id})
            indexed += wanted != index
    if NEW_UNIQUE not in indexes:
        op.create_index(NEW_UNIQUE, "ebro_accounts", ["phone_index"], unique=True)
    if encrypted or indexed or unreadable:
        _LOGGER.info("Ebro accounts: %d phone(s) encrypted, %d index(es) filled in, %d unreadable.", encrypted, indexed, unreadable)


def downgrade() -> None:
    conn = op.get_bind()
    columns, indexes = _shape(conn)
    if columns is None:
        return
    from app.security import crypto

    plain_by_id = {}
    for account_id, phone in conn.execute(text("SELECT id, phone FROM ebro_accounts")).all():
        if phone is None or not crypto.is_encrypted(phone):
            continue
        try:
            plain_by_id[account_id] = crypto.decrypt(phone, PHONE_CONTEXT)
        except crypto.DecryptionError as exc:
            raise RuntimeError(f"ebro_accounts id={account_id}: the phone does not open with the configured key; nothing changed. "
                               "Run the downgrade with the key of this database (ENCRYPTION_KEY or secret.key).") from exc
    numbers = [p for p in plain_by_id.values()]
    numbers += [p for (p,) in conn.execute(text("SELECT phone FROM ebro_accounts")).all() if p is not None and not crypto.is_encrypted(p)]
    if len(numbers) != len(set(numbers)):
        raise RuntimeError("Two Ebro accounts share a phone number under different area codes: the schema of 0051 keeps the number "
                           "unique on its own. Delete or disconnect one of them first; nothing changed.")
    if any(len(p) > 64 for p in numbers):
        raise RuntimeError("A phone is longer than the 64 characters of the schema of 0051; nothing changed.")
    for account_id, plain in plain_by_id.items():
        conn.execute(text("UPDATE ebro_accounts SET phone = :phone WHERE id = :id"), {"phone": plain, "id": account_id})
    with op.batch_alter_table("ebro_accounts") as batch:
        if NEW_UNIQUE in indexes:
            batch.drop_index(NEW_UNIQUE)
        if "phone_index" in columns:
            batch.drop_column("phone_index")
        if "token_saved_at" in columns:
            batch.drop_column("token_saved_at")
        batch.alter_column("phone", type_=sa.String(length=64), existing_type=sa.Text(), existing_nullable=False)
    if OLD_UNIQUE not in indexes:
        op.create_index(OLD_UNIQUE, "ebro_accounts", ["phone"], unique=True)
