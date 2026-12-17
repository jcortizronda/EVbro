"""The car's loan (the «Financiación» dialog of the car sheet and of Costes): its terms and its early repayments.

The figures come from services/financing.py; Costes adds the loan's interest and fees to the running costs (services/costs.py).
Reading needs `view` on the car; changing anything is the owner's, like the car sheet (security/access.py).
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Vehicle, VehicleLoanEvent
from app.db.session import get_db
from app.i18n import _
from app.services import costs, financing, zones
from app.timeutil import utcnow
from app.validation import RequestModel

router = APIRouter(tags=["Costs"])
MAX_EVENTS = 50                       # early repayments per car
MONEY_MAX = 10_000_000
MAX_FEE_PCT = 10.0                    # an early repayment fee, as a percentage of the capital repaid


class LoanIn(RequestModel):
    amount: float = Field(gt=0, le=MONEY_MAX)
    rate_pct: Optional[float] = Field(default=None, ge=0, le=financing.RATE_MAX_PCT)
    months: int = Field(ge=1, le=120)                        # length of the contract (services/financing.py)
    first_payment: datetime.date
    signed: Optional[datetime.date] = None                   # the day the money was paid out (the first period's interest)
    payment: Optional[float] = Field(default=None, gt=0, le=MONEY_MAX)
    balloon: Optional[float] = Field(default=None, ge=0, le=MONEY_MAX)
    opening_fee: Optional[float] = Field(default=None, ge=0, le=MONEY_MAX)               # a fixed opening fee (€) …
    opening_fee_pct: Optional[float] = Field(default=None, ge=0, le=MAX_FEE_PCT)       # … or a % of the amount financed
    linked_costs: Optional[float] = Field(default=None, ge=0, le=MONEY_MAX)


class LoanEventIn(RequestModel):
    date: datetime.date
    kind: str = Field(pattern="^(partial|cancel)$")
    amount: Optional[float] = Field(default=None, gt=0, le=MONEY_MAX)     # cancel: empty = the capital owed that day
    fee: Optional[float] = Field(default=None, ge=0, le=MONEY_MAX)                  # a fixed fee (€) …
    fee_pct: Optional[float] = Field(default=None, ge=0, le=MAX_FEE_PCT)          # … or a % of the capital repaid
    reduce: Optional[str] = Field(default=None, pattern="^(payment|term)$")


class RepaymentPreviewIn(RequestModel):
    date: datetime.date
    amount: float = Field(gt=0, le=MONEY_MAX)
    fee: Optional[float] = Field(default=None, ge=0, le=MONEY_MAX)                  # a fixed fee (€) …
    fee_pct: Optional[float] = Field(default=None, ge=0, le=MAX_FEE_PCT)          # … or a % of the capital repaid


def _midnight(day: datetime.date) -> datetime.datetime:
    return datetime.datetime(day.year, day.month, day.day)


async def _vehicle(session: AsyncSession, vin: str) -> Vehicle:
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    return vehicle


async def _payload(session: AsyncSession, vehicle: Vehicle, at: Optional[datetime.date] = None) -> Dict[str, Any]:
    """The terms as typed, the loan as of today (None without one) and, with `at`, what a cancellation that day would pay: the
    capital owed and, apart, the interest of the days since the previous payment."""
    loan = financing.from_vehicle(vehicle)
    tz = await zones.of_vin(session, vehicle.vin)
    today = utcnow().replace(tzinfo=datetime.timezone.utc).astimezone(tz).date()
    events = await costs.loan_events(session, vehicle.vin) if loan else []
    first = vehicle.loan_first_payment
    return {
        "terms": None if loan is None else {
            "amount": vehicle.loan_amount, "rate_pct": vehicle.loan_rate_pct, "months": vehicle.loan_months,
            "first_payment": first.date().isoformat() if first else None,
            "signed": vehicle.loan_signed.date().isoformat() if vehicle.loan_signed else None,
            "payment": vehicle.loan_payment, "balloon": vehicle.loan_balloon,
            "opening_fee": vehicle.loan_opening_fee, "opening_fee_pct": vehicle.loan_opening_fee_pct,
            "linked_costs": vehicle.loan_linked_costs},
        "status": financing.status(loan, today, events) if loan else None,
        "today": today.isoformat(),
        "owed_at": financing.owed_on(loan, events, at) if loan and at else None,      # {capital, interest, days} or None
    }


@router.get("/vehicles/{vin}/loan")
async def get_loan(vin: str, at: Optional[datetime.date] = Query(None), session: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """The car's loan: terms, state today and its early repayments; `at` adds what a cancellation that day pays (capital and the
    interest of its days, apart)."""
    return await _payload(session, await _vehicle(session, vin), at)


@router.put("/vehicles/{vin}/loan")
async def put_loan(vin: str, body: LoanIn, session: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """Sets the loan's terms (owner only). Its early repayments stay; one that no longer fits says so in the answer (`issue`)."""
    vehicle = await _vehicle(session, vin)
    if body.rate_pct is None and body.payment is None:
        raise HTTPException(status_code=422, detail=_("Escribe el TIN o la cuota mensual."))
    if body.opening_fee is not None and body.opening_fee_pct is not None:
        raise HTTPException(status_code=422, detail=_("La comisión va en porcentaje o en euros, no las dos."))
    if body.signed is not None and body.signed > body.first_payment:
        raise HTTPException(status_code=422, detail=_("La fecha de firma no puede ser posterior a la primera cuota."))
    try:
        financing.check(body.amount, body.months, body.rate_pct, body.payment, body.balloon)
    except financing.LoanError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    vehicle.loan_amount, vehicle.loan_rate_pct, vehicle.loan_months = body.amount, body.rate_pct, body.months
    vehicle.loan_first_payment, vehicle.loan_payment = _midnight(body.first_payment), body.payment
    vehicle.loan_signed = _midnight(body.signed) if body.signed else None
    vehicle.loan_balloon = body.balloon or None
    vehicle.loan_opening_fee, vehicle.loan_opening_fee_pct = body.opening_fee, body.opening_fee_pct
    vehicle.loan_linked_costs = body.linked_costs
    await session.commit()
    return await _payload(session, vehicle)


@router.delete("/vehicles/{vin}/loan")
async def delete_loan(vin: str, session: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """Removes the loan and its early repayments (owner only)."""
    vehicle = await _vehicle(session, vin)
    for column in ("loan_amount", "loan_rate_pct", "loan_months", "loan_first_payment", "loan_signed", "loan_payment", "loan_balloon",
                   "loan_opening_fee", "loan_opening_fee_pct", "loan_linked_costs"):
        setattr(vehicle, column, None)
    await session.execute(delete(VehicleLoanEvent).where(VehicleLoanEvent.vin == vin))
    await session.commit()
    return await _payload(session, vehicle)


@router.post("/vehicles/{vin}/loan/events")
async def add_loan_event(vin: str, body: LoanEventIn, session: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """An early repayment (owner only): part of the capital, reducing the payment or the term, or the whole loan. It must fall
    inside the loan, not after a cancellation, and repay no more than is owed that day."""
    vehicle = await _vehicle(session, vin)
    loan = financing.from_vehicle(vehicle)
    if loan is None:
        raise HTTPException(status_code=409, detail=_("Este coche no tiene préstamo."))
    count = (await session.execute(select(func.count()).select_from(VehicleLoanEvent).where(VehicleLoanEvent.vin == vin))).scalar_one()
    if count >= MAX_EVENTS:
        raise HTTPException(status_code=409, detail=_("Como mucho {p0} amortizaciones por coche.", p0=MAX_EVENTS))
    if body.fee is not None and body.fee_pct is not None:
        raise HTTPException(status_code=422, detail=_("La comisión va en porcentaje o en euros, no las dos."))
    reduce = (body.reduce or "term") if body.kind == "partial" else None
    new = financing.LoanEvent(date=body.date, kind=body.kind, amount=body.amount, fee=body.fee or 0.0, reduce=reduce or "term",
                              fee_pct=body.fee_pct)
    try:
        financing.check_event(loan, await costs.loan_events(session, vin), new)
    except financing.LoanError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    session.add(VehicleLoanEvent(vin=vin, date=_midnight(body.date), kind=body.kind, amount=body.amount, fee=body.fee or 0.0,
                                 fee_pct=body.fee_pct, reduce=reduce))
    await session.commit()
    return await _payload(session, vehicle)


@router.post("/vehicles/{vin}/loan/events/preview")
async def preview_loan_event(vin: str, body: RepaymentPreviewIn, session: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """«¿Y si amortizo?» (owner only, like adding one): what a partial repayment would do, both ways (`modes.term`, «reducir plazo»,
    and `modes.payment`, «reducir cuota»), without saving anything. The same figures the loan shows once it is saved
    (services/financing.preview_repayment); 422 when saving it would be refused."""
    vehicle = await _vehicle(session, vin)
    loan = financing.from_vehicle(vehicle)
    if loan is None:
        raise HTTPException(status_code=409, detail=_("Este coche no tiene préstamo."))
    if body.fee is not None and body.fee_pct is not None:
        raise HTTPException(status_code=422, detail=_("La comisión va en porcentaje o en euros, no las dos."))
    try:
        return financing.preview_repayment(loan, await costs.loan_events(session, vin), body.date, body.amount, fee=body.fee or 0.0,
                                           fee_pct=body.fee_pct)
    except financing.LoanError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.delete("/loan-events/{loan_event_id}")
async def delete_loan_event(loan_event_id: int, session: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """Removes an early repayment (owner only): the loan is worked out again without it."""
    row = await session.get(VehicleLoanEvent, loan_event_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No encontrado.")
    vin = row.vin
    await session.delete(row)
    await session.commit()
    return await _payload(session, await _vehicle(session, vin))
