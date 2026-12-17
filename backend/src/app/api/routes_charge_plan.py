"""Charge control: battery target, stop/start and scheduling (all through the car's charge schedule)."""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import entitlements
from app.api.request_timing import waits_for_ebro
from app.db.models import AppUser, Vehicle
from app.db.session import get_db
from app.security import auth
from app.security.auth import client_ip
from app.services.charge_manager import ChargeError, ChargeManager
from app.services.poller_commands import COMMAND_ACTOR
from app.validation import RequestModel
from app.vehicle.charging import duration_between


async def mark_command_actor(user: AppUser = Depends(auth.require_auth)) -> None:
    """The orders these routes make EVbro send carry, in the command audit, the account that asked for them (security audit B10)."""
    COMMAND_ACTOR.set(user.username)


router = APIRouter(prefix="/vehicles/{vin}/charge", tags=["ChargePlan"],
                   dependencies=[Depends(mark_command_actor), Depends(waits_for_ebro)])

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class TargetRequest(RequestModel):
    target_pct: int = Field(ge=0, le=100)   # the manager takes only TARGET_CHOICES; this keeps an absurd number out of it (E8)


class ScheduleRequest(RequestModel):
    start: str = Field(max_length=5)                                   # "HH:MM", local time
    end: Optional[str] = Field(default=None, max_length=5)             # "HH:MM"; may go past midnight
    duration_min: Optional[int] = Field(default=None, ge=1, le=24 * 60)   # alternative to `end`


class ReadyRequest(RequestModel):
    """«Batería a una hora» (services/charge_ready.py)."""
    ready_by: str = Field(max_length=5)                                # "HH:MM", local time the car must be ready by
    pct: int = Field(ge=50, le=100)                                    # battery wanted; the manager takes only TARGET_CHOICES
    power_kw: Optional[float] = Field(default=None, gt=0, le=50)       # charging power (the manager checks its range); none: the
                                                                       # slowest of the car's last charges where it is


def _minutes(hhmm: str, field: str) -> int:
    m = _HHMM.match((hhmm or "").strip())
    if not m:
        raise ChargeError("time_invalid", f"La hora «{field}» no es válida (usa HH:MM).")
    return int(m.group(1)) * 60 + int(m.group(2))


async def _check_vehicle(vin: str, session: AsyncSession) -> None:
    if (await session.execute(select(Vehicle.vin).where(Vehicle.vin == vin))).first() is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")


def _error(err: ChargeError) -> JSONResponse:
    return JSONResponse(status_code=err.status, content={"success": False, "detail": err.message, "reason": err.reason})


@router.get("/plan")
async def get_plan(vin: str, live: bool = False, session: AsyncSession = Depends(get_db)):
    """Charge control status. `live=true` adds the schedule the car actually has: a question to the cloud, answered from the
    last reading while that one is fresh (`charge_manager.CAR_SCHEDULE_CACHE_S`; an order about the plan makes the next one ask
    again). Any account that sees the car may call this, so without the cache it could make EVbro question the cloud with the
    owner's session at will (security audit of 27-11-2026, E7)."""
    await _check_vehicle(vin, session)
    return await ChargeManager.get_instance().state(vin, live=live)


@router.put("/target", dependencies=[Depends(entitlements.require("automation"))])
async def put_target(vin: str, req: TargetRequest, request: Request, session: AsyncSession = Depends(get_db)):
    """Battery target. 100 % removes the limit; below that, charging pauses when it is reached."""
    await _check_vehicle(vin, session)
    try:
        return await ChargeManager.get_instance().set_target(vin, req.target_pct, f"web {client_ip(request)}")
    except ChargeError as err:
        return _error(err)


@router.post("/stop")
async def post_stop(vin: str, request: Request, session: AsyncSession = Depends(get_db)):
    """Stop charging: schedules a window that has already ended (the car has no direct stop)."""
    await _check_vehicle(vin, session)
    try:
        return await ChargeManager.get_instance().stop(vin, f"web {client_ip(request)}")
    except ChargeError as err:
        return _error(err)


@router.post("/start")
async def post_start(vin: str, request: Request, session: AsyncSession = Depends(get_db)):
    """Start charging: removes the schedule or the pause so the car charges now."""
    await _check_vehicle(vin, session)
    try:
        return await ChargeManager.get_instance().start(vin, f"web {client_ip(request)}")
    except ChargeError as err:
        return _error(err)


@router.put("/schedule")
async def put_schedule(vin: str, req: ScheduleRequest, request: Request, session: AsyncSession = Depends(get_db)):
    """Schedules charging with a start time and (an end time or a duration)."""
    await _check_vehicle(vin, session)
    try:
        start = _minutes(req.start, "inicio")
        if (req.end is None) == (req.duration_min is None):
            raise ChargeError("schedule_invalid", "Indica la hora de fin o la duración (solo una de las dos).")
        duration = req.duration_min if req.end is None else duration_between(start, _minutes(req.end, "fin"))
        if req.end is not None and duration == 0:
            raise ChargeError("schedule_invalid", "La hora de inicio y la de fin no pueden ser la misma.")
        return await ChargeManager.get_instance().set_schedule(vin, start, int(duration), f"web {client_ip(request)}")
    except ChargeError as err:
        return _error(err)


@router.get("/ready")
async def get_ready(vin: str, by: str = Query(max_length=5), pct: int = Query(ge=50, le=100),
                    power: Optional[float] = Query(default=None, gt=0, le=50), session: AsyncSession = Depends(get_db)):
    """What «batería a una hora» would send, sending nothing: the power suggested for the place the car is in and the window
    worked out with it. Reads the database and the car's last reading only (never the cloud)."""
    await _check_vehicle(vin, session)
    try:
        return await ChargeManager.get_instance().ready_preview(vin, _minutes(by, "salida"), pct, power)
    except ChargeError as err:
        return _error(err)


@router.put("/ready", dependencies=[Depends(entitlements.require("automation"))])
async def put_ready(vin: str, req: ReadyRequest, request: Request, session: AsyncSession = Depends(get_db)):
    """«Batería a una hora»: a schedule done by `ready_by` with `pct` %, open an hour longer in case it runs late (worked out again
    each time the car is plugged in). `pct` becomes the battery target too: the two are one figure."""
    await _check_vehicle(vin, session)
    try:
        return await ChargeManager.get_instance().set_ready(vin, _minutes(req.ready_by, "salida"), req.pct, req.power_kw,
                                                            f"web {client_ip(request)}")
    except ChargeError as err:
        return _error(err)


@router.delete("/schedule")
async def delete_schedule(vin: str, request: Request, session: AsyncSession = Depends(get_db)):
    """Removes the charge schedule."""
    await _check_vehicle(vin, session)
    try:
        return await ChargeManager.get_instance().clear_schedule(vin, f"web {client_ip(request)}")
    except ChargeError as err:
        return _error(err)
