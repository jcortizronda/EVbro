"""Timetabled comfort: which schedules are due now, what each one switches on, and the bookkeeping that keeps each to one send
per day.

The poller calls `run_due` every loop (10 s). A schedule is due when, in the time zone of the car's owner (services/zones.py;
the server's when the account chose none), today's weekday is in `days`,
the current time is at or past `time_local` by less than `GRACE_MINUTES` (a restart at 07:59:55 still fires the 08:00 one),
and it has not already run today. Sending wakes the car: that is the point, and why it is opt-in per schedule.

What it switches on (`actions`, 02-12-2026): the climate at `temperature`, the steering wheel, the heat or the ventilation of each
seat, or «calentar todo» (the quick heating order, which already does the climate, the four seats, the wheel and the glass, so it
goes alone). The orders of one car never go together: they are sent one after another, `SEND_GAP_S` apart, in the order of
`ACTIONS`, also when two schedules of the car fall at the same time (`_car_lock`). Sending runs beside the polling loop.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import entitlements
from app.db.models import ClimateSchedule, Vehicle
from app.db.session import async_session_factory
from app.i18n import M
from app.services import zones
from app.services.command_actor import spawn

_LOGGER = logging.getLogger(__name__)
GRACE_MINUTES = 10
# When this process started (naive UTC): a schedule whose time fell before it found the server off (operations audit M2)
PROCESS_STARTED = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
TEMPERATURE_RANGE = (16.0, 30.0)
SEND_GAP_S = 15.0                                   # between two orders to the same car: the car takes them one at a time

# What a schedule may switch on: a closed list of command keys (never one that opens the car), in the order they are sent, with
# the name its result note gives each. Seat orders are the ones of the Confort buttons (level 3, 15 minutes).
_SEATS = (("conductor", "conductor"), ("pasajero", "copiloto"), ("tras_izq", "trasero izq."), ("tras_der", "trasero der."))
ACTIONS: Dict[str, str] = {
    "clima_on": "Clima",
    "calefaccion_rapida": "Calentar todo",
    "volante_caliente": "Volante",
    **{f"asiento_{cmd}_caliente": f"Calor {name}" for cmd, name in _SEATS},
    **{f"asiento_{cmd}_ventilacion": f"Ventilación {name}" for cmd, name in _SEATS},
}
DEFAULT_ACTIONS = ["clima_on"]                      # what every schedule did before `actions` existed (NULL in the database)
QUICK_HEAT = "calefaccion_rapida"


def parse_days(text: str) -> List[int]:
    out = []
    for part in (text or "").split(","):
        part = part.strip()
        if part.isdigit() and 0 <= int(part) <= 6 and int(part) not in out:
            out.append(int(part))
    return sorted(out)


def parse_actions(text: Optional[str]) -> List[str]:
    """The known orders of a stored `actions`, in sending order; none (NULL, or nothing known) is the climate alone."""
    wanted = {part.strip() for part in (text or "").split(",")}
    out = [key for key in ACTIONS if key in wanted]
    return out or list(DEFAULT_ACTIONS)


def check_actions(actions: Iterable[str]) -> List[str]:
    """What a person asked a schedule to switch on, in sending order. ValueError (its text for the person) when an order is not
    one of `ACTIONS`, nothing is chosen, «calentar todo» comes with something else, or one seat gets heat and ventilation."""
    wanted = set(actions)
    unknown = sorted(wanted - set(ACTIONS))
    if unknown:
        raise ValueError(f"No se puede programar: {', '.join(unknown)}.")
    if not wanted:
        raise ValueError("Elige qué encender.")
    if QUICK_HEAT in wanted and len(wanted) > 1:
        raise ValueError("«Calentar todo» ya enciende el clima, los asientos y el volante: va sola.")
    for cmd, _name in _SEATS:
        if {f"asiento_{cmd}_caliente", f"asiento_{cmd}_ventilacion"} <= wanted:
            raise ValueError("Un asiento no puede tener a la vez calor y ventilación.")
    return [key for key in ACTIONS if key in wanted]


def is_due(schedule: ClimateSchedule, now_local: datetime.datetime) -> bool:
    if not schedule.enabled or now_local.weekday() not in parse_days(schedule.days):
        return False
    if schedule.last_run_on == now_local.date():
        return False
    try:
        hh, mm = (int(x) for x in schedule.time_local.split(":"))
    except ValueError:
        return False
    start = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return start <= now_local < start + datetime.timedelta(minutes=GRACE_MINUTES)


def missed_while_off(schedule: ClimateSchedule, now_local: datetime.datetime) -> Optional[datetime.datetime]:
    """Today's time of a schedule that passed while this server was not running (started after it, the schedule already existing
    as it is now): it was never sent and nobody knew (operations audit M2). Its local start, or None."""
    if not schedule.enabled or now_local.weekday() not in parse_days(schedule.days) or schedule.last_run_on == now_local.date():
        return None
    try:
        hh, mm = (int(x) for x in schedule.time_local.split(":"))
    except ValueError:
        return None
    start = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if now_local < start + datetime.timedelta(minutes=GRACE_MINUTES):
        return None                                         # still due (or not yet): run_due sends it
    start_utc = start.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    if PROCESS_STARTED <= start_utc:
        return None                                         # the server was up then
    if any(at is not None and at >= start_utc for at in (schedule.created_at, schedule.changed_at)):
        return None                                         # created, switched on or given this time or these days after it
    return start


def serialize(s: ClimateSchedule) -> Dict:
    return {"id": s.id, "vin": s.vin, "time_local": s.time_local, "days": parse_days(s.days), "temperature": s.temperature,
            "actions": parse_actions(s.actions), "enabled": s.enabled, "label": s.label, "last_run_on": s.last_run_on.isoformat() if s.last_run_on else None,
            "last_result": s.last_result}


async def _tell_missed(session: AsyncSession, schedule: ClimateSchedule, missed: datetime.datetime) -> None:
    """Whoever sees the car learns that its climate was not switched on (operations audit M2): the note on the schedule alone
    was only read by someone who opened it, usually after finding a cold car."""
    from app.services.notification_service import NotificationService
    name = (await session.execute(select(Vehicle.name).where(Vehicle.vin == schedule.vin))).scalar_one_or_none() or schedule.vin[-6:]
    try:
        await NotificationService.dispatch(
            "climate_schedule", M("Programación no enviada: {p0}", p0=name),
            M("La programación de las {p0} no se envió porque el servidor de EVbro no estaba en marcha a esa hora.", p0=f"{missed:%H:%M}"),
            vin=schedule.vin)
    except Exception:                                     # noqa: BLE001 — telling is secondary: the schedule is already noted
        _LOGGER.exception("The missed climate schedule %s could not be notified", schedule.id)


Send = Callable[[str, str, Optional[Dict]], Awaitable[Dict]]
_LOCKS: Dict[str, Tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


def _car_lock(vin: str) -> asyncio.Lock:
    """One sequence of orders per car at a time: a schedule that falls while another of the same car is still sending waits."""
    loop = asyncio.get_running_loop()
    held = _LOCKS.get(vin)
    if held is None or held[0] is not loop:
        held = _LOCKS[vin] = (loop, asyncio.Lock())
    return held[1]


def summary(results: List[Tuple[str, Dict]], planned: Optional[List[str]] = None) -> str:
    """The note a schedule keeps of its last run: one order as before («OK · <message>»), several by name, with those that were
    not tried (no PIN or no session stops the rest)."""
    planned = planned or [key for key, _r in results]
    if len(planned) == 1:
        key, result = results[0]
        return (("OK · " if result.get("success") else "Fallo · ") + str(result.get("message") or ""))[:255]
    failed = [(ACTIONS[key], result) for key, result in results if not result.get("success")]
    if not failed:
        return ("OK · " + ", ".join(ACTIONS[key] for key, _r in results))[:255]
    good = [ACTIONS[key] for key, result in results if result.get("success")]
    untried = [ACTIONS[key] for key in planned[len(results):]]
    text = "Fallo · " + "; ".join(f"{name}: {result.get('message') or ''}" for name, result in failed)
    text += f" (bien: {', '.join(good)})" if good else ""
    text += f" (sin enviar: {', '.join(untried)})" if untried else ""
    return text[:255]


async def _send_car(vin: str, batch: List[Tuple[int, List[str], float]], send: Send) -> None:
    """The orders of the schedules of one car that fell due together, one after another, and the note of each schedule."""
    try:
        async with _car_lock(vin):
            first = True
            for schedule_id, actions, temperature in batch:
                results: List[Tuple[str, Dict]] = []
                for key in actions:
                    if not first:
                        await asyncio.sleep(SEND_GAP_S)
                    first = False
                    try:
                        result = await send(vin, key, {"temperature": temperature} if key == "clima_on" else None)
                    except Exception as ex:               # noqa: BLE001 — recorded on the schedule, the next order still goes
                        _LOGGER.warning("Scheduled '%s' for %s failed: %s", key, vin[-6:], ex)
                        result = {"success": False, "message": str(ex)}
                    results.append((key, result))
                    if result.get("reason") in ("pin", "session"):
                        break                             # no PIN or no session: the next orders would fail the same way
                async with async_session_factory() as session:
                    row = await session.get(ClimateSchedule, schedule_id)
                    if row is not None:
                        row.last_result = summary(results, actions)
                        await session.commit()
    except Exception:                                     # noqa: BLE001 — runs beside the polling loop: logged, never raised
        _LOGGER.exception("The scheduled orders of %s could not be sent", vin[-6:])


async def run_due(session: AsyncSession, send: Send, now_local: Optional[datetime.datetime] = None, *, wait: bool = True) -> int:
    """Send the orders of every due schedule of a connected car; the number of schedules that fell due.

    `send(vin, command_key, params)` returns the command result. `now_local` is the instant (an aware datetime, in any zone): each
    schedule is looked at on the clock of its car's owner. With `wait` the orders are sent before returning; the polling loop
    passes False and they go on beside it (a car's orders take `SEND_GAP_S` each)."""
    instant = now_local or datetime.datetime.now(datetime.timezone.utc)
    rows = (await session.execute(
        select(ClimateSchedule).join(Vehicle, Vehicle.vin == ClimateSchedule.vin)
        .where(ClimateSchedule.enabled.is_(True), Vehicle.is_manual.is_(False))
        .order_by(ClimateSchedule.time_local, ClimateSchedule.id))).scalars().all()
    zone_of = await zones.by_vin(session, sorted({s.vin for s in rows})) if rows else {}
    due: Dict[str, List[Tuple[int, List[str], float]]] = {}
    for s in rows:
        # a naive `now_local` is taken as it comes (the clock of whoever called), as before accounts had a zone
        now_local = instant.astimezone(zone_of.get(s.vin) or zones.server()) if instant.tzinfo is not None else instant
        missed = missed_while_off(s, now_local)
        if missed is not None:
            s.last_run_on = now_local.date()
            s.last_result = f"No enviado · el servidor no estaba en marcha a las {missed:%H:%M}"[:255]
            await session.commit()
            _LOGGER.warning("Climate schedule %s of %s missed: the server was not running at %s", s.id, s.vin[-6:], f"{missed:%H:%M}")
            await _tell_missed(session, s, missed)
            continue
        if not is_due(s, now_local):
            continue
        if not await entitlements.vin_allowed(s.vin, "automation"):
            continue                                      # this installation has switched timetables off for the car's account
        s.last_run_on = now_local.date()                 # mark BEFORE sending: a failure is not retried every 10 s
        await session.commit()
        due.setdefault(s.vin, []).append((s.id, parse_actions(s.actions), s.temperature))
    work = [_send_car(vin, batch, send) for vin, batch in due.items()]
    if wait:
        await asyncio.gather(*work)
        session.expire_all()                              # the notes were written by other sessions
    else:
        for item in work:
            spawn(item)
    return sum(len(batch) for batch in due.values())
