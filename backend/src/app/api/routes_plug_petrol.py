"""«¿Gasolina o enchufe?» for one car (services/plug_or_petrol.py): the Energía widget asks it. «view» on the car, like its trips."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Vehicle
from app.db.session import get_db
from app.i18n import _
from app.services import plug_or_petrol

router = APIRouter(tags=["Plug or petrol"])


@router.get("/vehicles/{vin}/plug-or-petrol")
async def plug_or_petrol_route(vin: str, session: AsyncSession = Depends(get_db)):
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail=_("Coche no encontrado."))
    if vehicle.fuel_type != "phev":
        return {"applies": False}
    return {"applies": True, **await plug_or_petrol.compare(session, vehicle)}
