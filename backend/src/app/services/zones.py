"""One time zone per manager account: the local clock everything about its cars is counted with.

Stored times are naive UTC. Months, days, the hour of a tariff, the hours of a schedule and the texts the server writes with a
time in them need a local clock, and until 29-11-2026 that was the server's (`TIMEZONE`) for everybody: an account in the Canary
Islands or in Portugal was one hour off (calculations audit A21). Now it is `app_users.timezone` of the car's owner (a manager);
a member account has no zone of its own and uses its manager's. **Empty means the server's zone**, so an account that never chose
one keeps exactly what it had.

Nothing is cached: the zone is read with the car (one indexed query), so a change applies to the next request and to the next
pass of the background jobs without anything to invalidate.
"""
from __future__ import annotations

import functools
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_timezone
from app.db.models import AppUser, Vehicle

# Offered first in Ajustes → Sistema: where Ebro sells the car and its islands
COMMON = ("Europe/Madrid", "Atlantic/Canary", "Europe/Lisbon", "Atlantic/Madeira", "Atlantic/Azores", "Europe/Andorra", "Africa/Ceuta")
# Only geographic names (and UTC): tzdata also carries aliases such as «EST5EDT» or «Etc/GMT+1», which nobody looks for in a list
_REGIONS = ("Africa/", "America/", "Antarctica/", "Arctic/", "Asia/", "Atlantic/", "Australia/", "Europe/", "Indian/", "Pacific/")


@functools.lru_cache(maxsize=1)
def names() -> List[str]:
    """Every zone an account may choose, sorted: tzdata's geographic names and `UTC`."""
    return sorted(z for z in available_timezones() if z == "UTC" or z.startswith(_REGIONS))


def is_valid(name: Optional[str]) -> bool:
    return bool(name) and name in names()


def server() -> ZoneInfo:
    """The server's zone (`TIMEZONE`): what an account without a zone of its own uses."""
    return get_timezone()


def chosen(name: Optional[str]) -> Optional[ZoneInfo]:
    """The zone an account chose, or None when it chose none (or the name is not one tzdata knows any more)."""
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def resolve(name: Optional[str]) -> ZoneInfo:
    """The zone to count with: the chosen one, else the server's."""
    return chosen(name) or server()


async def name_of_owner(session: AsyncSession, owner_id: Optional[int]) -> Optional[str]:
    if owner_id is None:
        return None
    return (await session.execute(select(AppUser.timezone).where(AppUser.id == owner_id))).scalar_one_or_none()


async def name_of_vin(session: AsyncSession, vin: str) -> Optional[str]:
    """The zone name chosen by the owner of the car (None: none chosen, no owner or no such car)."""
    return (await session.execute(select(AppUser.timezone).join(Vehicle, Vehicle.owner_id == AppUser.id)
                                  .where(Vehicle.vin == vin))).scalar_one_or_none()


async def of_vin(session: AsyncSession, vin: str) -> ZoneInfo:
    """The local clock of a car: its owner's zone, else the server's."""
    return resolve(await name_of_vin(session, vin))


async def of_owner(session: AsyncSession, owner_id: Optional[int]) -> ZoneInfo:
    return resolve(await name_of_owner(session, owner_id))


def space_owner_id(user: AppUser) -> Optional[int]:
    """The manager whose zone an account uses: itself, or the one that created it (security/access.space_owner_id)."""
    return user.id if user.role == "manager" else user.parent_id


async def name_of_user(session: AsyncSession, user: AppUser) -> Optional[str]:
    return await name_of_owner(session, space_owner_id(user))


async def of_user(session: AsyncSession, user: AppUser) -> ZoneInfo:
    """The zone of the space an account lives in: a member sees its manager's."""
    return resolve(await name_of_user(session, user))


async def by_vin(session: AsyncSession, vins: Optional[List[str]] = None) -> Dict[str, ZoneInfo]:
    """{vin: zone} of several cars in one query (background jobs that walk every car)."""
    stmt = select(Vehicle.vin, AppUser.timezone).outerjoin(AppUser, Vehicle.owner_id == AppUser.id)
    if vins is not None:
        stmt = stmt.where(Vehicle.vin.in_(vins))
    return {vin: resolve(name) for vin, name in (await session.execute(stmt)).all()}
