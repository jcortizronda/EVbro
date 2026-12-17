"""Fuel discounts of the manager's space (services/fuel_discounts.py): Repostajes → «Gasolineras cercanas» → «Mis descuentos».

Every account of the space reads them (its station lists use them); only the manager adds, changes or removes them, like the
geofences. Each route checks the discount belongs to the caller's space: an id from another space is «not found».
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser, FuelDiscount
from app.db.session import get_db
from app.i18n import _
from app.security import auth
from app.security.access import space_owner_id
from app.services import fuel_discounts

router = APIRouter(prefix="/fuel-discounts", tags=["Fuel discounts"])


class DiscountIn(BaseModel):
    brand: str = Field(max_length=60)
    kind: str = Field(max_length=10)
    amount: float = Field(ge=0, le=100)          # the real limits (50 cents, 20 %) are checked with their own message
    label: Optional[str] = Field(None, max_length=60)


def _clean(req: DiscountIn) -> DiscountIn:
    brand = " ".join(req.brand.split())
    label = " ".join((req.label or "").split()) or None
    problem = fuel_discounts.validate(brand, req.kind, req.amount, label)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    return DiscountIn(brand=brand, kind=req.kind, amount=round(req.amount, 2), label=label)


async def _own(session: AsyncSession, user: AppUser, discount_id: int) -> FuelDiscount:
    row = await session.get(FuelDiscount, discount_id)
    if row is None or row.owner_id != space_owner_id(user):
        raise HTTPException(status_code=404, detail=_("Descuento no encontrado."))
    return row


@router.get("")
async def list_discounts(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The space's discounts and the brands the form suggests."""
    found = await fuel_discounts.for_space(session, space_owner_id(user))
    return {"discounts": [fuel_discounts.public(d) for d in found], "brands": list(fuel_discounts.SUGGESTED_BRANDS)}


@router.post("")
async def add_discount(req: DiscountIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    owner = space_owner_id(user)
    clean = _clean(req)
    count = (await session.execute(select(func.count(FuelDiscount.id)).where(FuelDiscount.owner_id == owner))).scalar_one()
    if count >= fuel_discounts.MAX_PER_SPACE:
        raise HTTPException(status_code=409, detail=_("Ya tienes {p0} descuentos: quita alguno antes de añadir otro.", p0=fuel_discounts.MAX_PER_SPACE))
    row = FuelDiscount(owner_id=owner, **clean.model_dump())
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return fuel_discounts.public(fuel_discounts.as_discount(row))


@router.put("/{discount_id}")
async def change_discount(discount_id: int, req: DiscountIn, session: AsyncSession = Depends(get_db),
                          user: AppUser = Depends(auth.require_auth)):
    row = await _own(session, user, discount_id)
    for key, value in _clean(req).model_dump().items():
        setattr(row, key, value)
    await session.commit()
    await session.refresh(row)
    return fuel_discounts.public(fuel_discounts.as_discount(row))


@router.delete("/{discount_id}")
async def delete_discount(discount_id: int, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    row = await _own(session, user, discount_id)
    await session.delete(row)
    await session.commit()
    return {"status": "ok", "deleted_id": discount_id}
