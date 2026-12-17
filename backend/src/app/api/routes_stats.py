"""Statistics of a car's history, ready to draw (Más → Estadísticas)."""
from __future__ import annotations

import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Vehicle
from app.db.session import get_db
from app.services import month_review, stats, year_review

router = APIRouter(tags=["Stats"])


@router.get("/vehicles/{vin}/stats")
async def vehicle_stats(vin: str, period: str = Query("12m", max_length=12), frm: Optional[str] = Query(None, alias="from", max_length=10),
                        to: Optional[str] = Query(None, max_length=10), health: Optional[bool] = Query(None),
                        session: AsyncSession = Depends(get_db)):
    """Per-month km, energy, litres and money; consumption by speed; observed battery capacity; charges by place; idle drain.
    `health` asks for the battery health or leaves it out; by default it comes except for the periods of days (`30d`…), whose
    callers only use the totals (performance audit B2)."""
    if (await session.execute(select(Vehicle.id).where(Vehicle.vin == vin))).scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    return await stats.compute(session, vin, period, frm, to, with_health=health)


@router.get("/vehicles/{vin}/year-review")
async def get_year_review(vin: str, year: Optional[int] = Query(default=None, ge=2000, le=2100), session: AsyncSession = Depends(get_db)):
    """«Tu año»: the year's figures of the car (services/year_review.py). Without `year`, the newest year with records."""
    if (await session.execute(select(Vehicle.vin).where(Vehicle.vin == vin))).first() is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    if year is None:
        known = await year_review.years(session, vin)
        year = known[0] if known else datetime.date.today().year
    return await year_review.review(session, vin, year)


@router.get("/vehicles/{vin}/month-review")
async def get_month_review(vin: str, year: Optional[int] = Query(default=None, ge=2000, le=2100),
                           month: Optional[int] = Query(default=None, ge=1, le=12), session: AsyncSession = Depends(get_db)):
    """«Tu mes»: a month's figures of the car, ready to draw (services/month_review.py). Without `year` and `month`, the newest
    month with records."""
    if (await session.execute(select(Vehicle.vin).where(Vehicle.vin == vin))).first() is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    if year is None or month is None:
        known = await month_review.months(session, vin)
        today = datetime.date.today()
        year, month = (known[0]["year"], known[0]["month"]) if known else (today.year, today.month)
    return await month_review.review(session, vin, year, month)
