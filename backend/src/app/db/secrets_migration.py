"""Startup migration: encrypts the secrets still stored as plain text in the DB.

The encrypted columns are found automatically by walking the models (every one of type
`EncryptedText`/`EncryptedJSON`), so adding a new secret field does not require touching this.
It is idempotent: whatever already starts with `enc:v1:` is left alone.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Callable, List

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.models import Base, email_index_of, phone_index_of
from app.db.types import EncryptedJSON, EncryptedText
from app.security import crypto

_LOGGER = logging.getLogger("app.db.secrets_migration")


@dataclass(frozen=True)
class BlindIndex:
    """A column that holds an HMAC of another, encrypted, column (models.phone_index_of): its key derives from the encryption key,
    so a rotation recomputes it (db/key_rotation.py) and encrypting a legacy value fills it in. `extra` is the plain column that goes
    into the index with the value (the area code)."""
    table: str
    pk: str
    column: str                                             # the index ("phone_index")
    value: str                                              # the encrypted column it is computed from ("phone")
    context: str                                            # that column's context ("ebro_accounts.phone")
    extra: str
    compute: Callable[[str, object, bytes], str]            # (plain value, extra, key) → index

    @property
    def label(self) -> str:
        return f"{self.table}.{self.column}"


BLIND_INDEXES: List[BlindIndex] = [
    # An account that signs in by e-mail keeps its phone empty and has no phone index (models._keep_phone_index)
    BlindIndex("ebro_accounts", "id", "phone_index", "phone", "ebro_accounts.phone", "area_code",
               lambda plain, area, key: phone_index_of(area, plain, key=key) if plain else None),
    BlindIndex("ebro_accounts", "id", "email_index", "email", "ebro_accounts.email", "login_type",
               lambda plain, _login_type, key: email_index_of(plain, key=key) if plain else None),
]


def encrypted_columns():
    """[(table, pk_column, [encrypted columns])] according to the models."""
    out = []
    for table in Base.metadata.sorted_tables:
        cols = [c for c in table.columns if isinstance(c.type, (EncryptedText, EncryptedJSON))]
        if cols:
            pk = list(table.primary_key.columns)[0]
            out.append((table, pk, cols))
    return out


async def widen_columns_to_text(conn: AsyncConnection) -> None:
    """PostgreSQL: the columns were VARCHAR(n)/JSON and the encrypted value is longer."""
    if conn.dialect.name != "postgresql":
        return
    for table, _pk, cols in encrypted_columns():
        for col in cols:
            using = f' USING "{col.name}"::text'
            await conn.execute(text(f'ALTER TABLE "{table.name}" ALTER COLUMN "{col.name}" TYPE TEXT{using}'))


async def encrypt_legacy_secrets(conn: AsyncConnection) -> int:
    """Encrypts the plain-text values. Returns how many fields it encrypted."""
    done = 0
    for table, pk, cols in encrypted_columns():
        indexes = {i.value: i for i in BLIND_INDEXES if i.table == table.name}
        extra = [table.columns[i.extra] for i in indexes.values() if i.extra not in {c.name for c in [pk, *cols]}]
        names = ", ".join(f'"{c.name}"' for c in [pk, *cols, *extra])
        rows = (await conn.execute(text(f'SELECT {names} FROM "{table.name}"'))).mappings().all()
        for row in rows:
            changes = {}
            for col in cols:
                raw = row[col.name]
                if raw is None or crypto.is_encrypted(raw):
                    continue
                plain = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
                changes[col.name] = crypto.encrypt(plain, col.type.context)
                index = indexes.get(col.name)
                if index is not None:                       # a value found by its blind index: the index goes with it
                    changes[index.column] = index.compute(plain, row[index.extra], crypto.get_key())
            if changes:
                sets = ", ".join(f'"{k}" = :{k}' for k in changes)
                await conn.execute(
                    text(f'UPDATE "{table.name}" SET {sets} WHERE "{pk.name}" = :_pk'),
                    {**changes, "_pk": row[pk.name]},
                )
                done += sum(1 for name in changes if name in {c.name for c in cols})
    if done:
        _LOGGER.info("Encrypted %d secret fields that were in plain text.", done)
    return done
