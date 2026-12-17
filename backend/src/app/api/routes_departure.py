"""Scheduled departure («Reserva tu viaje»): what the car has and changing it. services/departure.py."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.request_timing import waits_for_ebro
from app.api.routes_charge_plan import mark_command_actor
from app.db.models import Vehicle
from app.db.session import get_db
from app.security.auth import client_ip
from app.services import departure, zones
from app.services.poller import VehiclePoller
from app.validation import RequestModel

router = APIRouter(prefix="/vehicles/{vin}/departure", tags=["Departure"],
                   dependencies=[Depends(mark_command_actor), Depends(waits_for_ebro)])


class Departure(RequestModel):
    time: str = Field(max_length=5)        # "HH:MM", local time
    enabled: bool = False
    days: Optional[List[int]] = Field(default=None, max_length=7)      # 1 = Monday … 7 = Sunday; left out = as the car has them


class DepartureRequest(RequestModel):
    departures: List[Departure] = Field(min_length=1, max_length=departure.MAX_DEPARTURES)


async def _raw(vin: str, session: AsyncSession) -> dict:
    """The car's latest raw reading: the one in memory, or the last one saved (after a restart nothing is in memory yet)."""
    if (await session.execute(select(Vehicle.vin).where(Vehicle.vin == vin))).first() is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    return await departure.latest_raw(session, vin)


@router.get("")
async def get_departure(vin: str, session: AsyncSession = Depends(get_db)):
    """The scheduled departure the car has (local time; the first one, if it holds several). `known` is False if the cloud has
    not returned it for this car."""
    return departure.read_plan(await _raw(vin, session), await zones.of_vin(session, vin))


@router.put("")
async def put_departure(vin: str, req: DepartureRequest, request: Request, session: AsyncSession = Depends(get_db)):
    """Changes the time, the days and the switch of the car's scheduled departure (one, like the official app). It is sent with
    the PIN stored on the account, like the charge schedule."""
    raw = await _raw(vin, session)
    tz = await zones.of_vin(session, vin)              # the hour typed is the owner's local one; the car keeps it in UTC
    try:
        key, params = departure.build_order([d.model_dump() for d in req.departures], raw, tz)
    except departure.DepartureError as err:
        return JSONResponse(status_code=422, content={"success": False, "detail": err.message, "reason": err.reason})
    result = await VehiclePoller.get_instance().execute_internal(vin, key, params, origin=f"web {client_ip(request)}")
    if not result.get("success"):
        return JSONResponse(status_code=424, content={"success": False, "detail": result.get("message") or "El coche no aceptó la orden.",
                                                       "reason": result.get("reason") or "error", "code": result.get("code")})
    # What was asked for, as the car will have it: the reading that follows the order confirms it
    sent = {"mainSwitcher": params["mainSwitcher"],
            "appointmentTravelSetVOS": [{"travelTime": e["travelTime"], "travelDate": e["travelWeekday"], "switcher": e["switcher"]}
                                        for e in params["appointmentTravelAOS"]]}
    return {"success": True, **departure.read_plan(sent, tz)}
