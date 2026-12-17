"""Shared position: a link that shows where a car is, on a map, to whoever has it, for a while.

The car's manager makes it (only the owner of the car: `security/access.py`, level `owner`) for one hour, four hours or «until the
car stops» (the first drive that ends after the link was made; with a ceiling of `DURATIONS["trip"]`), and can cut it at any time.

**What the link shows:** the car's position and when it was read; nothing else (no name, plate, battery or route). The page is
public (`/c/<token>`, main.py) and asks `/c/<token>/pos` every half minute: that reads the database only, never the Ebro cloud, so
a link being watched does not make EVbro ask the cloud for anything more (rule 6 of AGENTS.md).

**The token** is 32 random bytes (`secrets.token_urlsafe`), so it cannot be guessed; only its SHA-256 is stored, as with the
password-reset links. A link that is unknown, cut or over gets the same answer. Ended links are deleted after `KEEP_ENDED_DAYS`.
"""
from __future__ import annotations

import datetime
import hashlib
import re
import secrets
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Drive, GpsPosition, ShareLink, Vehicle
from app.timeutil import utcnow

DURATIONS: Dict[str, int] = {"1h": 60, "4h": 240, "trip": 12 * 60}     # minutes; «trip» = until the car stops, at most 12 h
MAX_ACTIVE_PER_CAR = 10
KEEP_ENDED_DAYS = 30
TOKEN_BYTES = 32
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{40,60}$")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def well_formed(token: str) -> bool:
    """A token as `create` makes them: anything else is not even looked up."""
    return bool(_TOKEN.match(token or ""))


def _iso(value: Optional[datetime.datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value is not None else None


async def _car_stopped(session: AsyncSession, link: ShareLink) -> bool:
    """«Until the car stops»: a drive of the car has ended after the link was made (the one under way then, or a later one)."""
    return (await session.execute(select(Drive.id).where(
        Drive.vin == link.vin, Drive.end_time.is_not(None), Drive.end_time >= link.created_at).limit(1))).first() is not None


async def _alive(session: AsyncSession, link: ShareLink, now: datetime.datetime) -> bool:
    """Is the link still on? One that has just run out because the car stopped is marked ended."""
    if link.ended_at is not None or link.expires_at <= now:
        return False
    if link.until_stop and await _car_stopped(session, link):
        link.ended_at = now
        await session.commit()
        return False
    return True


async def create(session: AsyncSession, vin: str, user_id: int, kind: str, label: Optional[str] = None,
                 now: Optional[datetime.datetime] = None) -> Tuple[ShareLink, str]:
    """A new link: (row, token). The token is returned here only; the database keeps its hash. Raises ValueError."""
    if kind not in DURATIONS:
        raise ValueError("Elige cuánto dura el enlace.")
    now = now or utcnow()
    if len(await active(session, vin, now)) >= MAX_ACTIVE_PER_CAR:
        raise ValueError("Este coche ya tiene 10 enlaces activos: corta alguno antes de crear otro.")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    label = (label or "").strip()[:60] or None
    row = ShareLink(vin=vin, token_hash=_hash(token), created_by=user_id, created_at=now,
                    expires_at=now + datetime.timedelta(minutes=DURATIONS[kind]), until_stop=kind == "trip", label=label)
    session.add(row)
    await session.commit()
    return row, token


async def active(session: AsyncSession, vin: str, now: Optional[datetime.datetime] = None) -> List[ShareLink]:
    """The car's links that are on now, newest first."""
    now = now or utcnow()
    rows = (await session.execute(select(ShareLink).where(
        ShareLink.vin == vin, ShareLink.ended_at.is_(None), ShareLink.expires_at > now).order_by(ShareLink.created_at.desc()))).scalars().all()
    return [r for r in rows if await _alive(session, r, now)]


async def end(session: AsyncSession, vin: str, share_id: int, now: Optional[datetime.datetime] = None) -> bool:
    """Cuts one of the car's links. False when the car has no such link."""
    row = (await session.execute(select(ShareLink).where(ShareLink.id == share_id, ShareLink.vin == vin))).scalar_one_or_none()
    if row is None:
        return False
    if row.ended_at is None:
        row.ended_at = now or utcnow()
        await session.commit()
    return True


async def resolve(session: AsyncSession, token: str, now: Optional[datetime.datetime] = None) -> Optional[ShareLink]:
    """The link behind a token, while it is on; None for an unknown, cut or ended one (all alike)."""
    if not well_formed(token):
        return None
    now = now or utcnow()
    row = (await session.execute(select(ShareLink).where(ShareLink.token_hash == _hash(token)))).scalar_one_or_none()
    if row is None or not await _alive(session, row, now):
        return None
    return row


async def position(session: AsyncSession, vin: str) -> Optional[Dict[str, Any]]:
    """Where the car is: the newest of the position the cloud gave at the last reading and the last GPS fix (Traccar), with when.
    None when neither is known."""
    car = (await session.execute(select(Vehicle.latitude, Vehicle.longitude, Vehicle.last_seen).where(Vehicle.vin == vin))).first()
    best: Optional[Tuple[datetime.datetime, float, float]] = None
    if car is not None and car.latitude is not None and car.longitude is not None:
        best = (car.last_seen or datetime.datetime.min, car.latitude, car.longitude)
    fix = (await session.execute(select(GpsPosition.timestamp, GpsPosition.latitude, GpsPosition.longitude).where(
        GpsPosition.vin == vin).order_by(GpsPosition.timestamp.desc()).limit(1))).first()
    if fix is not None and fix.latitude is not None and (best is None or fix.timestamp > best[0]):
        best = (fix.timestamp, fix.latitude, fix.longitude)
    if best is None:
        return None
    at, lat, lon = best
    return {"lat": round(lat, 5), "lon": round(lon, 5), "at": _iso(at) if at != datetime.datetime.min else None}


def serialize(row: ShareLink) -> Dict[str, Any]:
    """For the manager's list (never the token: it cannot be shown again)."""
    return {"id": row.id, "label": row.label, "created_at": _iso(row.created_at), "expires_at": _iso(row.expires_at),
            "until_stop": bool(row.until_stop)}


async def purge(session: AsyncSession, now: Optional[datetime.datetime] = None) -> int:
    """Deletes the links ended or run out more than KEEP_ENDED_DAYS ago."""
    cutoff = (now or utcnow()) - datetime.timedelta(days=KEEP_ENDED_DAYS)
    result = await session.execute(delete(ShareLink).where(or_(ShareLink.ended_at < cutoff, ShareLink.expires_at < cutoff)))
    await session.commit()
    return result.rowcount or 0
