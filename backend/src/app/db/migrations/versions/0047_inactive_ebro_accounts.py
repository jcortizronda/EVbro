"""Ebro accounts that are no longer connected keep no credentials: password, PIN and session emptied. Idempotent.

«Desconectar la cuenta de Ebro» only switched the account off until 28-11-2026, and connecting another account left the previous
one inactive with everything inside until this revision's commit (security audit of 27-11-2026, M6). The code empties them now;
this cleans the rows that were left behind before: every account that is not active loses its password (an EMPTY one, stored
encrypted like any other: the column does not admit NULL, and that is what a disconnected account holds), its PIN and its stored
session, and the session file on disk goes too (`data/accounts/<id>/`), as on a disconnection.

Active accounts are never touched. A row that is already empty is left as it is, so running it again changes nothing.

The old per-car copies of a session (`data/<vin>/token.json`, from before 09-11-2026) are removed for the cars of a manager who
has no account connected, but only when the server has no Ebro account of its own in the environment: with one, those files are
that account's live sessions.

Revision ID: 0047_inactive_ebro_accounts
Revises: 0046_vehicle_charge_loss
Create Date: 2026-11-29
"""
from __future__ import annotations

import logging
import os

from alembic import op
from sqlalchemy import inspect, text

revision = "0047_inactive_ebro_accounts"
down_revision = "0046_vehicle_charge_loss"
branch_labels = None
depends_on = None

_LOGGER = logging.getLogger("app.db.migrations.0047")
PASSWORD_CONTEXT = "ebro_accounts.password"          # the authenticated data of that column (db/types.py)
INACTIVE = "(is_active = :no OR is_active IS NULL)"  # what the app does not treat as a connected account


def _already_empty(password, pin, token_data) -> bool:
    from app.security import crypto
    if pin is not None or token_data is not None or not crypto.is_encrypted(password):
        return False
    try:
        return crypto.decrypt(password, PASSWORD_CONTEXT) == ""
    except crypto.DecryptionError:                   # written with another key: unreadable, so not a known-empty value
        return False


def upgrade() -> None:
    conn = op.get_bind()
    if "ebro_accounts" not in inspect(conn).get_table_names():
        return
    rows = conn.execute(text(f"SELECT id, user_id, password, pin, token_data FROM ebro_accounts WHERE {INACTIVE}"), {"no": False}).all()
    if not rows:
        return
    from app.config import get_data_dir, settings
    from app.security import crypto
    from app.services.accounts import valid_vin
    from app.services.ebro_sessions import remove_account_session

    emptied = 0
    for account_id, _user_id, password, pin, token_data in rows:
        if not _already_empty(password, pin, token_data):
            conn.execute(text(f"UPDATE ebro_accounts SET password = :empty, pin = NULL, token_data = NULL WHERE id = :id AND {INACTIVE}"),
                         {"empty": crypto.encrypt("", PASSWORD_CONTEXT), "id": account_id, "no": False})
            emptied += 1
        remove_account_session(account_id)           # nothing happens when the folder is not there

    # The per-car copies of managers left without a connected account (see the docstring for the server's own account)
    car_files = 0
    if not (settings.EBRO_PHONE and settings.EBRO_PASSWORD):
        connected = {uid for (uid,) in conn.execute(text("SELECT user_id FROM ebro_accounts WHERE is_active = :yes"), {"yes": True}).all()}
        owners = {row[1] for row in rows if row[1] is not None and row[1] not in connected}
        for owner_id in owners:
            for (vin,) in conn.execute(text("SELECT vin FROM vehicles WHERE owner_id = :owner"), {"owner": owner_id}).all():
                if not valid_vin(vin):
                    continue
                try:
                    os.remove(os.path.join(get_data_dir(), vin, "token.json"))
                    car_files += 1
                except OSError:                      # no such file (the usual case) or one that cannot be removed: never a reason to stop the start
                    pass
    if emptied or car_files:
        _LOGGER.info("Emptied the credentials of %d disconnected Ebro account(s) and removed %d old session file(s).", emptied, car_files)


def downgrade() -> None:
    pass                                             # deleted credentials do not come back
