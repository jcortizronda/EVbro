"""«Avísame» (services/car_timers.py): since when the car is parked or charging, and the account's own timers on it. Anyone who sees
the car may set one: it is a notice for that account alone and changes nothing of the car (security/access.py, `view`)."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser, Vehicle
from app.db.session import get_db
from app.i18n import _
from app.security import auth
from app.services import car_timers, zones
from app.validation import RequestModel

router = APIRouter(tags=["Timers"])


class TimerRequest(RequestModel):
    kind: Literal["parked", "charging"]
    minutes: Optional[int] = Field(default=None, ge=car_timers.MIN_MINUTES, le=car_timers.MAX_MINUTES)
    at: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")      # local «HH:MM»

    @model_validator(mode="after")
    def _one_way(self):
        if (self.minutes is None) == (self.at is None):
            raise ValueError("minutes or at")
        return self


def _iso(d):
    return d.isoformat() + "Z" if d else None


async def _state(session: AsyncSession, vin: str, user: AppUser) -> dict:
    found = await car_timers.anchors(session, vin)
    return {"parked_since": _iso(found["parked"]), "charging_since": _iso(found["charging"]),
            "timers": [car_timers.as_dict(t) for t in await car_timers.running(session, vin, user.id)]}


@router.get("/vehicles/{vin}/timers")
async def get_timers(vin: str, user: AppUser = Depends(auth.require_auth), session: AsyncSession = Depends(get_db)):
    """Since when the car is parked and charging (None when it is not), and the timers this account has running on it."""
    return await _state(session, vin, user)


@router.post("/vehicles/{vin}/timers")
async def set_timer(vin: str, req: TimerRequest, user: AppUser = Depends(auth.require_auth), session: AsyncSession = Depends(get_db)):
    """Sets (or replaces) this account's timer of that kind: `minutes` after the anchor, or at the local time `at`."""
    if (await session.execute(select(Vehicle.vin).where(Vehicle.vin == vin))).first() is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    try:
        await car_timers.set_timer(session, vin, user.id, req.kind, await zones.of_vin(session, vin), minutes=req.minutes, at=req.at)
    except car_timers.TimerError as e:
        if e.code == "no_anchor" and req.kind == "parked":
            raise HTTPException(status_code=409, detail=_("El coche ya no está aparcado.")) from None
        if e.code == "no_anchor":
            raise HTTPException(status_code=409, detail=_("El coche ya no está cargando.")) from None
        if e.code == "past":
            raise HTTPException(status_code=422, detail=_("Esa hora ya ha pasado.")) from None
        raise HTTPException(status_code=422, detail=_("Elige entre 5 minutos y 24 horas.")) from None
    await session.commit()
    return await _state(session, vin, user)


@router.delete("/vehicles/{vin}/timers/{timer_id}")
async def cancel_timer(vin: str, timer_id: int, user: AppUser = Depends(auth.require_auth), session: AsyncSession = Depends(get_db)):
    """Takes this account's timer back."""
    if not await car_timers.cancel(session, vin, user.id, timer_id):
        raise HTTPException(status_code=404, detail="No encontrado.")
    await session.commit()
    return await _state(session, vin, user)
