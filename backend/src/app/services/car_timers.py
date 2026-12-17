"""«Avísame»: a notice some time after the car was parked or a charge began (owner's request, 14-12-2026).

Inicio says «Aparcado sobre las 14:30» and Carga «Cargando desde las 13:10»; from either a person asks to be told after some time (a
blue zone, a charger with a time limit). Each timer belongs to the account that set it and only that account is told, through its
usual channels (Web Push, Telegram, webhook).

- **The anchors** come from the history, never from the cloud: parked = the end of the car's last closed drive, when no drive is open;
  charging = the start of the open charging session. «Sobre las»: a drive is closed by the reads, so its end is as exact as they are.
- **One timer per account, car and kind**: a new one replaces the one running.
- **It ends on its own** when its anchor is gone or changed: the car drove off (an open drive, or a newer end) or the charge ended.
- `run_due` rides on the poller's periodic jobs (every pass of the loop, ~10 s): the notice does not wait for the car's next read.
"""
from __future__ import annotations

import datetime
import logging
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CarTimer, ChargingSession, Drive, Vehicle
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

KINDS = ("parked", "charging")
MIN_MINUTES = 5
MAX_MINUTES = 24 * 60
ANCHOR_SLACK = datetime.timedelta(minutes=5)       # a drive whose end moved by less (a read that refined it) is the same parking
LEAD = datetime.timedelta(minutes=1)               # a timer must ring at least this far ahead


class TimerError(ValueError):
    """Why a timer cannot be set: `code` is «no_anchor» (not parked / not charging), «past» or «bad_time»."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def parked_since(session: AsyncSession, vin: str) -> Optional[datetime.datetime]:
    """End of the last closed drive (naive UTC), or None when a drive is open or the car has none."""
    open_drive = (await session.execute(select(Drive.id).where(Drive.vin == vin, Drive.end_time.is_(None)).limit(1))).scalar_one_or_none()
    if open_drive is not None:
        return None
    return (await session.execute(select(Drive.end_time).where(Drive.vin == vin, Drive.end_time.is_not(None))
                                  .order_by(Drive.end_time.desc()).limit(1))).scalar_one_or_none()


async def charging_since(session: AsyncSession, vin: str) -> Optional[datetime.datetime]:
    """Start of the open charging session (naive UTC), or None."""
    return (await session.execute(select(ChargingSession.start_time)
                                  .where(ChargingSession.vin == vin, ChargingSession.end_time.is_(None))
                                  .order_by(ChargingSession.start_time.desc()).limit(1))).scalar_one_or_none()


async def anchors(session: AsyncSession, vin: str) -> Dict[str, Optional[datetime.datetime]]:
    return {"parked": await parked_since(session, vin), "charging": await charging_since(session, vin)}


def _running():
    return (CarTimer.fired_at.is_(None), CarTimer.cancelled_at.is_(None))


async def running(session: AsyncSession, vin: str, user_id: int) -> List[CarTimer]:
    return list((await session.execute(select(CarTimer).where(CarTimer.vin == vin, CarTimer.user_id == user_id, *_running())
                                       .order_by(CarTimer.due_at))).scalars().all())


def due_from(anchor: datetime.datetime, tz: datetime.tzinfo, *, minutes: Optional[int] = None,
             at: Optional[str] = None) -> datetime.datetime:
    """When the timer rings (naive UTC): `minutes` after the anchor, or at the local time `at` («HH:MM») of the anchor's day (the
    next day if that time had already passed when the anchor began)."""
    if minutes is not None:
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise TimerError("bad_time")
        return anchor + datetime.timedelta(minutes=minutes)
    try:
        hour, minute = (int(x) for x in (at or "").split(":"))
        local_anchor = anchor.replace(tzinfo=datetime.timezone.utc).astimezone(tz)
        local = local_anchor.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except (ValueError, TypeError):
        raise TimerError("bad_time") from None
    if local <= local_anchor:
        local += datetime.timedelta(days=1)
    due = local.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    if due - anchor > datetime.timedelta(minutes=MAX_MINUTES):
        raise TimerError("bad_time")
    return due


async def set_timer(session: AsyncSession, vin: str, user_id: int, kind: str, tz: datetime.tzinfo, *,
                    minutes: Optional[int] = None, at: Optional[str] = None) -> CarTimer:
    """Sets (or replaces) the account's timer of that kind on the car. The caller commits."""
    if kind not in KINDS:
        raise TimerError("bad_time")
    anchor = (await anchors(session, vin))[kind]
    if anchor is None:
        raise TimerError("no_anchor")
    due = due_from(anchor, tz, minutes=minutes, at=at)
    now = utcnow()
    if due < now + LEAD:
        raise TimerError("past")
    for old in await running(session, vin, user_id):
        if old.kind == kind:
            old.cancelled_at, old.cancel_reason = now, "replaced"
    timer = CarTimer(vin=vin, user_id=user_id, kind=kind, anchor_at=anchor, due_at=due, created_at=now)
    session.add(timer)
    await session.flush()
    return timer


async def cancel(session: AsyncSession, vin: str, user_id: int, timer_id: int) -> bool:
    """The account takes its own timer back. False when there is no such running timer. The caller commits."""
    timer = (await session.execute(select(CarTimer).where(CarTimer.id == timer_id, CarTimer.vin == vin, CarTimer.user_id == user_id,
                                                          *_running()))).scalar_one_or_none()
    if timer is None:
        return False
    timer.cancelled_at, timer.cancel_reason = utcnow(), "user"
    return True


def _same(a: Optional[datetime.datetime], b: datetime.datetime) -> bool:
    return a is not None and abs(a - b) <= ANCHOR_SLACK


async def run_due(now: Optional[datetime.datetime] = None) -> int:
    """Rings the timers whose time has come and ends those whose car moved or whose charge ended. Returns how many rang."""
    from app.db.session import async_session_factory
    from app.services import zones
    from app.services.notification_service import NotificationService

    now = now or utcnow()
    rang = 0
    async with async_session_factory() as session:
        timers = (await session.execute(select(CarTimer).where(*_running()))).scalars().all()
        if not timers:
            return 0
        found: Dict[str, Dict[str, Optional[datetime.datetime]]] = {}
        to_ring: List[CarTimer] = []
        for timer in timers:
            if timer.vin not in found:
                found[timer.vin] = await anchors(session, timer.vin)
            if not _same(found[timer.vin].get(timer.kind), timer.anchor_at):
                timer.cancelled_at, timer.cancel_reason = now, ("moved" if timer.kind == "parked" else "charge_ended")
            elif timer.due_at <= now:
                timer.fired_at = now
                to_ring.append(timer)
        await session.commit()                # noted before telling: a failure to send never rings it twice
        for timer in to_ring:
            car = (await session.execute(select(Vehicle.name).where(Vehicle.vin == timer.vin))).scalar_one_or_none()
            tz = await zones.of_vin(session, timer.vin)
            since = timer.anchor_at.replace(tzinfo=datetime.timezone.utc).astimezone(tz).strftime("%H:%M")
            minutes = round((timer.due_at - timer.anchor_at).total_seconds() / 60)
            try:
                await NotificationService.notify_car_timer(timer.user_id, timer.vin, car or "", timer.kind, since, minutes)
                rang += 1
            except Exception:                 # noqa: BLE001 — logged; the other timers still ring
                _LOGGER.exception("Could not send the timer notice of %s", timer.vin[-6:])
    return rang


def as_dict(timer: CarTimer) -> dict:
    iso = lambda d: d.replace(tzinfo=datetime.timezone.utc).isoformat() if d else None   # noqa: E731
    return {"id": timer.id, "kind": timer.kind, "anchor_at": iso(timer.anchor_at), "due_at": iso(timer.due_at)}
