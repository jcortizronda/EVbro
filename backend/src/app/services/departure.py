"""Scheduled departure («Reserva tu viaje» in the official app): the car keeps its battery warm before the time you leave.

The app's own text: «El aislamiento de la batería comienza 1 hora y 30 minutos antes de su salida». The plan lives in the car;
EVbro stores nothing. It is READ from what the cloud already returns on every reading (`travelQuery`, merged into the raw
data: `mainSwitcher` and `appointmentTravelSetVOS`) and CHANGED with the `appointmentTravel` order (core/catalog.py).
docs/ebro-protocol.md, «Salida programada».

What is known and what is not (2026-11-21):
  * `travelTime` is minutes of the day in UTC, like the scheduled charge: the official app passes both through the same
    time-zone helper (`CommonUtils::dateTimeZone`). Checked on 2026-11-22: the app showed 08:00 (UTC+1) for a stored 420.
  * ONE schedule, like the official app, which offers a single time with its days (not a time per day). The reading is a
    list and a car can hold more than one entry (an S800 had two): EVbro shows the first and, on saving, sends that one alone,
    as the official app does. What the cloud does with the other entries then has not been observed.
  * Weekdays (`travelWeekday` / `travelDate`) are taken as 1 = Monday … 7 = Sunday: the week picker of the official app lists
    them from Monday to Sunday. DEDUCED from that picker, not yet checked against a car with a single day chosen. The
    days travel as chosen: a departure so close to midnight that its UTC time falls on another day is not corrected (it is not
    known whether the car reads the days in local time or in UTC).

Summer and winter time (2026-12-09): the car keeps `travelTime` in UTC, so after a clock change a departure set at 08:00 would
leave at 09:00 (or 07:00). A departure EVbro itself set is sent again once, with the UTC minutes moved so its local time stays
(`resend_after_clock_change`, called from the charge manager's periodic check). EVbro stores no plan of its own for this: the
record of what it set, and when, is the latest departure order in `command_audit`. A departure set in the official app is not
touched: there is no way to know which offset it was set under.
"""
from __future__ import annotations

import copy
import datetime
import logging
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CommandAudit, TelemetrySnapshot, Vehicle
from app.db.session import async_session_factory
from app.services import zones
from app.services.notification_service import NotificationService
from app.services.poller_commands import AUDIT_SENDING
from app.vehicle.charging import local_minutes_to_utc, utc_minutes_to_local
from app.vehicle.constants import MINUTES_PER_DAY

_LOGGER = logging.getLogger("app.services.departure")

ALL_DAYS = [1, 2, 3, 4, 5, 6, 7]
DEFAULT_TIME_UTC_MIN = 420            # what every car has before anybody touches it
MAX_DEPARTURES = 1                    # one schedule (a time and its days), like the official app
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
ORDERS = ("salida_prog_on", "salida_prog_off")   # the catalogue keys that change the departure (core/catalog.py)
CLOCK_CHANGE_ORIGIN = "automático (cambio de hora)"
RETRY_AFTER = datetime.timedelta(minutes=30)      # a resend that failed is tried once more after this


class DepartureError(Exception):
    """The plan asked for is not valid. `reason` is stable for the interface."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason, self.message = reason, message


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _days(value: Any) -> List[int]:
    days = sorted({_int(d) for d in value if 1 <= _int(d) <= 7}) if isinstance(value, list) else []
    return days or list(ALL_DAYS)


def _entries(raw: Optional[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    entries = (raw or {}).get("appointmentTravelSetVOS")
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else None


def read_plan(raw: Optional[Dict[str, Any]], tz: ZoneInfo, now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """The plan as the car has it, in local time. `known` is False when the cloud has not returned it for this car."""
    entries = _entries(raw)
    if entries is None:
        return {"known": False, "enabled": None, "departures": [], "timezone": str(tz)}
    master = _int((raw or {}).get("mainSwitcher")) == 1
    departures = []
    for e in entries[:MAX_DEPARTURES]:
        local = utc_minutes_to_local(_int(e.get("travelTime"), DEFAULT_TIME_UTC_MIN), tz, now)
        departures.append({"time": f"{local // 60:02d}:{local % 60:02d}", "days": _days(e.get("travelDate")),
                           # a departure only counts when its own switch and the master one are both on
                           "enabled": master and _int(e.get("switcher")) == 1})
    return {"known": True, "enabled": any(d["enabled"] for d in departures), "departures": departures, "timezone": str(tz)}


def build_order(wanted: List[Dict[str, Any]], raw: Optional[Dict[str, Any]], tz: ZoneInfo,
                now: Optional[datetime.datetime] = None) -> Tuple[str, Dict[str, Any]]:
    """The order (catalogue key, params) that leaves the car with `wanted`: a list with the one schedule, {time "HH:MM",
    enabled, days}. `days` (1 = Monday … 7 = Sunday) may be left out: the schedule then keeps the days the car has."""
    current = _entries(raw) or []
    if not isinstance(wanted, list) or len(wanted) != MAX_DEPARTURES:
        raise DepartureError("plan_invalid", "Envía una sola programación: la hora, los días y si está activada.")
    entries = []
    for i, item in enumerate(wanted):
        match = _HHMM.match(str(item.get("time") or "").strip())
        if not match:
            raise DepartureError("time_invalid", "La hora de salida no es válida (usa HH:MM).")
        local = int(match.group(1)) * 60 + int(match.group(2))
        if item.get("days") is not None:
            chosen = item["days"] if isinstance(item["days"], list) else []
            if not chosen or any(isinstance(d, bool) or not isinstance(d, int) or not 1 <= d <= 7 for d in chosen):
                raise DepartureError("days_invalid", "Elige al menos un día de la semana.")
            days = sorted(set(chosen))
        else:
            days = _days(current[i].get("travelDate")) if i < len(current) else list(ALL_DAYS)
        entries.append({"switcher": 1 if item.get("enabled") else 0, "travelTime": local_minutes_to_utc(local, tz, now),
                        "travelWeekday": days})
    master = 1 if any(e["switcher"] for e in entries) else 0
    return ("salida_prog_on" if master else "salida_prog_off"), {"mainSwitcher": master, "appointmentTravelAOS": entries}


async def latest_raw(session: AsyncSession, vin: str) -> Dict[str, Any]:
    """The car's latest raw reading: the one in memory, or the last one saved (after a restart nothing is in memory yet). It is
    what the poller already read: nothing is asked of the cloud here."""
    from app.services.poller import VehiclePoller
    raw = (VehiclePoller.get_instance().get_latest(vin) or {}).get("raw_data")
    if not raw:
        raw = (await session.execute(select(TelemetrySnapshot.raw_data).where(TelemetrySnapshot.vin == vin)
                                     .order_by(desc(TelemetrySnapshot.timestamp)).limit(1))).scalar_one_or_none()
    return raw or {}


# ───────────────────────── summer and winter time ─────────────────────────
def _sent_entries(params: Any) -> Optional[List[Dict[str, Any]]]:
    """The entries a departure order carried (`appointmentTravelAOS`), checked. None when the audit row holds no plan: an order
    sent without one travels with the catalogue's body, a time nobody chose."""
    entries = params.get("appointmentTravelAOS") if isinstance(params, dict) else None
    if not isinstance(entries, list) or not entries:
        return None
    for e in entries:
        time_utc = e.get("travelTime") if isinstance(e, dict) else None
        if (isinstance(time_utc, bool) or not isinstance(time_utc, int) or not 0 <= time_utc < MINUTES_PER_DAY
                or not isinstance(e.get("travelWeekday"), list)):
            return None
    return entries


def sent_enabled(params: Any) -> bool:
    """Whether a departure order left a departure on: the master switch and at least one entry's own switch."""
    entries = _sent_entries(params)
    return entries is not None and _int(params.get("mainSwitcher")) == 1 and any(_int(e.get("switcher")) == 1 for e in entries)


def car_holds(raw: Optional[Dict[str, Any]], params: Any) -> bool:
    """Whether the car's reading still has exactly what a departure order sent: the master switch and, entry by entry, the UTC
    time, the days and the switch. False when the cloud has not returned the plan for this car, or when it changed since (in the
    official app, for one): then it is not EVbro's any more. A car holding more entries than were sent is compared on the first."""
    sent, held = _sent_entries(params), _entries(raw)
    if sent is None or held is None or len(held) < len(sent):
        return False
    if _int((raw or {}).get("mainSwitcher"), -1) != _int(params.get("mainSwitcher")):
        return False
    return all(_int(h.get("travelTime"), -1) == s["travelTime"] and _days(h.get("travelDate")) == _days(s["travelWeekday"])
               and _int(h.get("switcher"), -1) == _int(s.get("switcher")) for h, s in zip(held[:len(sent)], sent, strict=True))


def shifted(params: Dict[str, Any], minutes: int) -> Dict[str, Any]:
    """The order `params` with every UTC time moved back by `minutes` (how much the zone's UTC offset grew), round the clock, so
    each departure keeps its local time. The days and the switches stay as they were sent (the days are not moved to another day
    when the UTC time crosses midnight, as `build_order` does not move them either)."""
    out = copy.deepcopy(params)
    for e in out["appointmentTravelAOS"]:
        e["travelTime"] = (e["travelTime"] - minutes) % MINUTES_PER_DAY
    return out


def _offset_min(at: datetime.datetime, tz: ZoneInfo) -> int:
    offset = at.astimezone(tz).utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else 0


def clock_shift(row: CommandAudit, tz: ZoneInfo, now: datetime.datetime) -> int:
    """How many minutes the zone's UTC offset has moved since the departure order `row` was sent (0: nothing to do). Only an
    order that EVbro sent, the car's cloud accepted and that left a departure on counts.

    Both instants are measured in the CURRENT zone of the car's owner: a change of zone alone (Ajustes → Sistema) moves no offset
    here, so it sends nothing, as for the scheduled charge; the car keeps the same UTC time, which the page shows in the new zone.
    The offsets themselves, not `local_minutes_to_utc` with today's date, give the new time: on the night of the change that
    helper reads an hour that does not exist (02:30 on the last Sunday of March) with the old offset."""
    if row.command != "salida_prog_on" or not row.success or row.timestamp is None or not sent_enabled(row.params):
        return 0
    sent_at = row.timestamp.replace(tzinfo=datetime.timezone.utc)          # the audit keeps naive UTC
    return _offset_min(now, tz) - _offset_min(sent_at, tz)


async def _latest_orders(session: AsyncSession) -> List[CommandAudit]:
    """The latest departure order of each car, successful or not (an order under way counts too: it is not successful yet)."""
    newest = select(func.max(CommandAudit.id)).where(CommandAudit.command.in_(ORDERS)).group_by(CommandAudit.vin)
    return list((await session.execute(select(CommandAudit).where(CommandAudit.id.in_(newest)))).scalars())


# Rows already logged as skipped (audit id, why): each one is said once, not on every check
_SKIPPED: set = set()


def reset_state() -> None:
    """Forgets which skipped rows were already logged, as a restart does (the tests start each one from here)."""
    _SKIPPED.clear()


def _skip(row_id: int, vin: str, why: str, text: str) -> None:
    if (row_id, why) not in _SKIPPED:
        _SKIPPED.add((row_id, why))
        _LOGGER.info("Departure (%s): the clock changed, not sent again: %s", vin[-6:], text)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


async def _has_stored_pin(vin: str) -> bool:
    from app.services.poller import VehiclePoller
    return await VehiclePoller.get_instance().has_stored_pin(vin)


def _server_stopping() -> bool:
    from app.services.poller import VehiclePoller
    return VehiclePoller.stopping


def _is_failed_resend(row: CommandAudit) -> bool:
    """An automatic resend after a clock change that the car's cloud did not accept (one still under way does not count)."""
    return (row.command == "salida_prog_on" and row.client_ip == CLOCK_CHANGE_ORIGIN and not row.success
            and row.code != AUDIT_SENDING)


async def _previous_order(session: AsyncSession, row: CommandAudit) -> Optional[CommandAudit]:
    return (await session.execute(select(CommandAudit).where(CommandAudit.vin == row.vin, CommandAudit.command.in_(ORDERS),
                                                             CommandAudit.id < row.id)
                                  .order_by(desc(CommandAudit.id)).limit(1))).scalar_one_or_none()


async def _tell_failed(vin: str, detail: Optional[str]) -> None:
    """The retry failed too: whoever sees the car learns that the departure is an hour off and must be saved again."""
    async with async_session_factory() as session:
        name = (await session.execute(select(Vehicle.name).where(Vehicle.vin == vin))).scalar_one_or_none() or vin[-6:]
    try:
        await NotificationService.notify_departure_clock_change_failed(name, detail, vin=vin)
    except Exception:                                # noqa: BLE001 — telling is secondary
        _LOGGER.exception("Departure (%s): the failed resend could not be notified", vin[-6:])


async def resend_after_clock_change(now: datetime.datetime,
                                    send: Callable[[str, str, Dict[str, Any], str], Awaitable[Dict[str, Any]]], *,
                                    may_send: Optional[Callable[[str], bool]] = None,
                                    has_pin: Optional[Callable[[str], Awaitable[bool]]] = None) -> List[str]:
    """Sends again, once per clock change, each departure EVbro set whose zone has changed between summer and winter time since,
    with its UTC time moved so the local one stays. Returns the cars it was sent to.

    Sent only when all of these hold: the car's latest departure order is a successful `salida_prog_on` that left a departure on
    (the «original»); the owner's zone has another UTC offset now than when it was sent; the car's last reading (memory, or the
    last one saved) still holds exactly what that order sent; and the account has its PIN stored (without it, nothing is written
    to the audit and it is tried again on the next check, once the PIN is saved). `may_send(vin)` is asked last, right before
    sending: the charge manager's spacing of automatic actions (it notes the turn as taken). The new order is audited with the
    new offset, so the next check finds nothing to do.

    One retry: when the latest order is a failed resend and the one before it is the original, it is sent once more
    RETRY_AFTER later, with the same conditions measured on the original. If that fails too, the accounts that see the car are
    told and nothing more is sent (the latest order is then a failed resend after another one); a new order of the person's
    (saving the departure) ends it all, as it becomes the latest.

    Cheap: one query on the audit (and one more for a car whose latest order is a failed resend), and the reading only of a car
    whose offset moved. It never asks the cloud anything."""
    has_pin = has_pin or _has_stored_pin
    due = []
    async with async_session_factory() as session:
        rows = await _latest_orders(session)
        if not rows:
            return []
        zone_of = await zones.by_vin(session, [r.vin for r in rows])
        for row in rows:
            tz = zone_of.get(row.vin)
            if tz is None:
                continue
            original, retry = row, False
            if _is_failed_resend(row):
                if now - row.timestamp.replace(tzinfo=datetime.timezone.utc) < RETRY_AFTER:
                    continue
                original, retry = await _previous_order(session, row), True
                if original is None or _is_failed_resend(original):
                    continue                         # the retry failed too (or nothing to retry): stop for good
            minutes = clock_shift(original, tz, now)
            if not minutes:
                continue
            if not car_holds(await latest_raw(session, row.vin), original.params):
                _skip(row.id, row.vin, "changed", "the car does not hold what EVbro sent (changed elsewhere, or not read yet)")
                continue
            due.append((row.vin, row.id, original.params, minutes, tz, retry))
    done = []
    for vin, row_id, params, minutes, tz, retry in due:
        if _server_stopping():
            break                                    # sent now, its answer would be cut off by the stop: the next start sends it
        try:
            if not await has_pin(vin):
                _skip(row_id, vin, "pin", "no PIN stored")
                continue
            if may_send is not None and not may_send(vin):
                continue                             # spaced from the latest automatic action: on a later check
            order = shifted(params, minutes)
            before = params["appointmentTravelAOS"][0]["travelTime"]
            local = (before + _offset_min(now, tz) - minutes) % MINUTES_PER_DAY
            _LOGGER.info("Departure (%s): the clock changed (summer/winter time), sending it again%s at %s local (UTC %s -> %s)",
                         vin[-6:], " (retry)" if retry else "", _hhmm(local), _hhmm(before),
                         _hhmm(order["appointmentTravelAOS"][0]["travelTime"]))
            result = await send(vin, "salida_prog_on", order, CLOCK_CHANGE_ORIGIN)
        except Exception:                            # noqa: BLE001 — one car's failure must not stop the others
            _LOGGER.exception("Departure (%s): unexpected error sending it again after the clock change", vin[-6:])
            continue
        if result.get("success"):
            done.append(vin)
            continue
        # The car or its cloud said no (a code), or the account's matter (no session, no PIN): not a fault of EVbro's code. Only a
        # failure with neither (an unexpected one, already logged with its trace by the poller) goes to the project's reports.
        _LOGGER.warning("Departure (%s): sending it again after the clock change failed%s: %s", vin[-6:],
                        " again; the accounts are told" if retry else ", one retry in 30 min",
                        result.get("message") or result.get("reason"),
                        extra={"telemetry": not result.get("code") and result.get("reason") is None})
        if retry:
            await _tell_failed(vin, result.get("message"))
    return done
