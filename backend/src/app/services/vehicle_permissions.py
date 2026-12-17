"""Each car's permissions as its cloud lists them (`vehicles.denied_permissions`), read at most once a day.

The list (`queryVehicleAuthority`, core/permissions.py) is per account and car and hardly ever changes, so it is read:

* when the account's cars are listed (connecting the account, «Sincronizar»): `refresh_soon`;
* otherwise once every `REFRESH_S` per car, plus a fixed per-car offset of up to `JITTER_S` so the cars of a server do not all
  ask at the same minute (`refresh_due`, a periodic job of the polling loop, services/poller_jobs.py). Never from the fast read loop.

The call goes to the BFF, not to the car: it does not wake it. Only cars that can be read (an account connected, a session that
works) are asked. A failure is logged without the VIN (its last six characters) and changes nothing: the last list stays, or
none, which means «unknown» (everything shown and sent as before); it is tried again after `RETRY_S`. Nothing here can make a
read or an order fail.
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
from typing import TYPE_CHECKING, Dict, Iterable, Optional

from sqlalchemy import select

from app.core import permissions
from app.db.models import Vehicle
from app.db.session import async_session_factory
from app.services import vehicle_runtime
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.services.command_actor import spawn
from app.timeutil import utcnow

if TYPE_CHECKING:
    from app.services.poller import VehiclePoller

_LOGGER = logging.getLogger(__name__)

REFRESH_S = 24 * 3600            # once a day per car
JITTER_S = 3 * 3600              # each car's fixed offset on top, from its VIN
RETRY_S = 6 * 3600               # after a failed read
CHECK_PERIOD_S = 3600            # how often the polling loop looks for a car whose turn has come

_last_attempt: Dict[str, datetime.datetime] = {}       # vin → the last time it was asked, answered or not (this process)


def reset_state() -> None:
    """Forget the attempts of this process (tests: tests/conftest.py `reset_process_state`)."""
    _last_attempt.clear()


def jitter_s(vin: str) -> int:
    """A fixed offset per car (0 … JITTER_S seconds): the same every day, different between cars."""
    return int(hashlib.sha256(vin.encode()).hexdigest()[:8], 16) % JITTER_S


def is_due(vin: str, permissions_at: Optional[datetime.datetime], now: datetime.datetime) -> bool:
    """Whether the car's list should be read now: never read, or read more than a day (plus its offset) ago, and not tried in
    the last `RETRY_S`."""
    tried = _last_attempt.get(vin)
    if tried is not None and (now - tried).total_seconds() < RETRY_S:
        return False
    if permissions_at is None:
        return True
    return (now - permissions_at).total_seconds() >= REFRESH_S + jitter_s(vin)


async def denied_of(vin: str) -> Optional[frozenset]:
    """The permission ids the cloud denies this car, as last read; None when unknown (never read, or the car is gone)."""
    try:
        async with async_session_factory() as session:
            stored = (await session.execute(select(Vehicle.denied_permissions).where(Vehicle.vin == vin))).scalar_one_or_none()
    except Exception:                                     # noqa: BLE001 — unknown permissions: the order goes as before
        _LOGGER.warning("Could not read the stored permissions of %s", vin[-6:])
        return None
    if not isinstance(stored, list):
        return None
    return frozenset(int(x) for x in stored if isinstance(x, int) or (isinstance(x, str) and x.isdigit()))


async def refresh(poller: "VehiclePoller", vin: str) -> bool:
    """Read the car's list from its cloud and keep it. True when a list was stored. Never raises."""
    _last_attempt[vin] = utcnow()
    try:
        ctx = poller.context(vin)
        loop = asyncio.get_running_loop()
        async with poller.cloud_lock(vin):
            denied = await loop.run_in_executor(CLOUD_EXECUTOR, permissions.query_denied, ctx)
    except Exception as e:                                # noqa: BLE001 — a missing list only means «unknown»
        _LOGGER.warning("Could not read the permissions of %s: %s", vin[-6:], type(e).__name__)
        return False
    if denied is None:
        _LOGGER.info("The cloud gave no readable permission list for %s", vin[-6:])
        return False
    try:
        async with async_session_factory() as session:
            vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
            if vehicle is None:
                return False
            vehicle.denied_permissions = sorted(denied)
            vehicle.permissions_at = utcnow()
            await session.commit()
    except Exception:                                     # noqa: BLE001
        _LOGGER.warning("Could not store the permissions of %s", vin[-6:])
        return False
    _LOGGER.debug("Permissions of %s: %d denied", vin[-6:], len(denied))
    return True


async def refresh_due(poller: "VehiclePoller", now: Optional[datetime.datetime] = None) -> int:
    """The periodic job: every readable car whose turn has come, one after another. Returns how many were asked."""
    now = now or utcnow()
    readable = set(getattr(poller, "pollable_vins", None) or ())
    if not readable:
        return 0
    async with async_session_factory() as session:
        rows = (await session.execute(select(Vehicle.vin, Vehicle.permissions_at)
                                      .where(Vehicle.vin.in_(readable), Vehicle.is_manual.is_(False)))).all()
    asked = 0
    for vin, permissions_at in rows:
        if not is_due(vin, permissions_at, now) or _session_paused(vin):
            continue
        await refresh(poller, vin)
        asked += 1
    return asked


def _session_paused(vin: str) -> bool:
    """A car whose last read found the session dead: asking would only get another «no»."""
    return vehicle_runtime.peek(vin).poll.session_paused is not None


def refresh_soon(poller: "VehiclePoller", vins: Iterable[str]) -> None:
    """After the account's cars were listed (connected, «Sincronizar»): read their lists now, beside the request."""
    for vin in vins:
        spawn(refresh(poller, vin))
