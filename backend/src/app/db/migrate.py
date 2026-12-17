"""Schema migrations with Alembic, driven by the app at startup.

How a database gets here (see `session.init_db`):
  * **tracked** (it has `alembic_version`): only `upgrade head` runs; the pending revisions in `migrations/versions/` are applied.
  * **not tracked and empty**: the tables are created from today's models and the database is stamped at head.
  * **not tracked, with tables** (created before Alembic, 29-10-2026): the legacy path completes the baseline, the database is
    stamped at the BASE revision and every revision runs. It used to be stamped at head as well, which was right only while head
    and base were the same: such a database would have skipped the columns and data fixes of 0002 onwards (structure audit M5).
    Every revision guards itself with «if it does not exist yet», so running them over a fuller schema does no harm.

Alembic's commands are synchronous and `env.py` opens its own event loop, so they run in a worker thread.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Optional

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncEngine

MIGRATIONS_DIR = Path(__file__).with_name("migrations")
# Alembic announces every autogenerate plugin at INFO on each start: noise in the server log. "Running upgrade/stamp" lines stay.
logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)


def alembic_config(url: Optional[str] = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    if url:
        cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_current_head() or ""


async def is_tracked(engine: AsyncEngine) -> bool:
    """Does this database already have Alembic's version table?"""
    async with engine.connect() as conn:
        return await conn.run_sync(lambda sync_conn: inspect(sync_conn).has_table("alembic_version"))


async def upgrade_to_head(url: Optional[str] = None) -> None:
    await asyncio.to_thread(command.upgrade, alembic_config(url), "head")


async def stamp_head(url: Optional[str] = None) -> None:
    await asyncio.to_thread(command.stamp, alembic_config(url), "head")


def base_revision() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_base() or ""


async def stamp_base(url: Optional[str] = None) -> None:
    await asyncio.to_thread(command.stamp, alembic_config(url), base_revision())


async def has_tables(engine: AsyncEngine) -> bool:
    """Does the database hold any table at all (a pre-Alembic install, not an empty one)?"""
    async with engine.connect() as conn:
        return await conn.run_sync(lambda sync_conn: bool(inspect(sync_conn).get_table_names()))
