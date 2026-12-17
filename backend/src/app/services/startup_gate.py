"""What must hold before this process starts polling the cars (operations audit of 27-11-2026, M1 and M8).

* **One poller per database.** The poller, its per-account locks, the car's MQTT channel and the last readings live in memory: two
  processes on the same database (a restored copy with network, the old machine after a move, a second `docker compose up`) would
  log the accounts out of each other and send every alert and scheduled order twice. A PostgreSQL advisory lock, held on a
  connection of its own for the life of the process, lets only one poll. SQLite (tests, a trial install) has no second process.
* **A sane clock.** On 22-11-2026 the server started believing it was April and stored readings and an order with a false date.
  If now is earlier than the newest stored reading, the clock is wrong: nothing is polled until it is right.

When something does not hold, the web still works (people can see their history) and the gate is tried again every minute, so a
lock left by a dead process or a clock fixed by NTP lets polling start on its own. `/health/ready` reports it meanwhile.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Awaitable, Callable, Optional

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.models import TelemetrySnapshot
from app.db.session import async_session_factory, engine
from app.timeutil import utcnow

_LOGGER = logging.getLogger("app.services.startup_gate")

LOCK_KEY = 4_571_398_262          # any constant shared by every EVbro process on the same database
CLOCK_MARGIN = datetime.timedelta(hours=1)
RETRY_EVERY_S = 60.0

_lock_conn: Optional[AsyncConnection] = None
waiting_reason: Optional[str] = None      # why polling has not started yet (None once it has, or before the first check)


async def _clock_problem() -> Optional[str]:
    async with async_session_factory() as session:
        newest = (await session.execute(select(func.max(TelemetrySnapshot.timestamp)))).scalar()
    now = utcnow()
    if newest is not None and now < newest - CLOCK_MARGIN:
        return f"the clock says {now:%Y-%m-%d %H:%M} UTC but a reading is stored at {newest:%Y-%m-%d %H:%M}: the clock is wrong"
    return None


async def _take_lock() -> bool:
    """True when this process holds the poller's lock (always on a database without advisory locks)."""
    global _lock_conn
    if engine.dialect.name != "postgresql":
        return True
    if _lock_conn is not None:
        return True
    conn = await engine.connect()
    try:
        got = bool((await conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY})).scalar())
        # A session-level lock outlives the transaction: ending it here keeps the connection from sitting «idle in transaction»
        # for the life of the process, which a server-side idle_in_transaction_session_timeout
        # would end, taking the lock with it.
        await conn.commit()
    except Exception:
        await conn.close()
        raise
    if not got:
        await conn.close()
        return False
    _lock_conn = conn                          # kept open: the lock lasts as long as this connection
    return True


async def check() -> Optional[str]:
    """None when this process may poll; otherwise the reason it may not (in English, for the log)."""
    problem = await _clock_problem()
    if problem:
        return problem
    if not await _take_lock():
        return "another EVbro process is already polling this database"
    return None


async def open_then(start: Callable[[], Awaitable[None]], every_s: float = RETRY_EVERY_S) -> None:
    """Starts the polling now if the gate is open, else tries again every `every_s` seconds until it is (runs as a task)."""
    global waiting_reason
    while True:
        try:
            problem = await check()
        except Exception as ex:                                       # noqa: BLE001 — the database may be restarting: try again
            problem = f"could not check ({type(ex).__name__})"
        if problem is None:
            if waiting_reason is not None:
                _LOGGER.warning("Polling starts now: %s no longer holds", waiting_reason)
            waiting_reason = None
            await start()
            return
        if waiting_reason != problem:
            _LOGGER.error("Polling not started: %s. The web keeps working; trying again every %d s.", problem, int(every_s))
        waiting_reason = problem
        await asyncio.sleep(every_s)


async def release() -> None:
    global _lock_conn
    conn, _lock_conn = _lock_conn, None
    if conn is not None:
        try:
            await conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
        finally:
            await conn.close()
