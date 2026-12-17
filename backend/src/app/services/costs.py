"""Vehicle cost balance: purchase, charges, refuels, maintenance, expenses (insurance, taxes…) and the loan's interest and fees. Read only: entries are added
in Energía (charges), Gastos (refuels and expenses) and Mantenimiento (interventions). Moved out of api/routes_costs.py, whose
handler the car book used to call (structure audit of 27-11-2026, M2)."""
from __future__ import annotations

import datetime
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.config import get_timezone
from app.db.models import (
    ChargingSession,
    Drive,
    Expense,
    MaintenanceItem,
    MaintenanceLog,
    Refuel,
    Vehicle,
    VehicleLoanEvent,
)
from app.services import financing, odometer, periods, zones
from app.services.expense_categories import CATEGORIES as EXPENSE_CATEGORIES
from app.services.manual_charges import energy_kwh  # the charger's kWh when known: an estimate of the energy paid for
from app.timeutil import utcnow

MAINT_ORIGIN_LABEL = {"official": "Revisión oficial", "itv": "ITV", "oneoff": "Intervención puntual", "custom": "Tarea propia"}


def _local_day(day: datetime.date, tz) -> datetime.datetime:
    """The start of a local calendar day as a naive UTC time, how the tables keep time (so the period bounds apply to it)."""
    return datetime.datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(datetime.timezone.utc).replace(tzinfo=None)



def _by_cost(charges: float, refuels: float, maintenance: float, financing: float, expenses: Dict[str, float]) -> List[Dict[str, Any]]:
    """The running cost split by what it went on: the four kinds of cost the page totals and each category of the expenses."""
    rows = [("charges", "Cargas", charges), ("refuels", "Repostajes", refuels), ("maintenance", "Mantenimiento", maintenance),
            ("financing", "Financiación", financing)]
    rows += [(f"expense:{k}", EXPENSE_CATEGORIES.get(k, k), v) for k, v in expenses.items()]
    return [{"key": k, "label": label, "amount": round(v, 2)} for k, label, v in sorted(rows, key=lambda r: -r[2]) if round(v or 0.0, 2) > 0]

async def loan_events(session: AsyncSession, vin: str) -> List[financing.LoanEvent]:
    """The early repayments of the car's loan (table `vehicle_loan_events`)."""
    rows = (await session.execute(select(VehicleLoanEvent).where(VehicleLoanEvent.vin == vin).order_by(VehicleLoanEvent.date, VehicleLoanEvent.id))).scalars()
    return [financing.event_from_row(r) for r in rows]


async def loan_costs(session: AsyncSession, vehicle: Vehicle, tz, bounds: periods.Bounds
                     ) -> Tuple[Optional[Dict[str, Any]], List[Tuple[datetime.datetime, float]]]:
    """(state of the car's loan today or None, its costs inside the period as (UTC time, €)). Only interest and fees count, as they
    fall due (early repayment fees included): the capital is part of the purchase price (services/financing.py)."""
    loan = financing.from_vehicle(vehicle)
    if loan is None:
        return None, []
    today = utcnow().replace(tzinfo=datetime.timezone.utc).astimezone(tz).date()
    events = await loan_events(session, vehicle.vin)
    dated = [(_local_day(day, tz), amount) for day, amount in financing.cost_events(loan, today, events)]
    return financing.status(loan, today, events), [(when, amount) for when, amount in dated if periods.inside(when, bounds)]


def _month(d: datetime.datetime, tz=None) -> str:
    """The local month of a stored (naive UTC) time, as Carga and Estadísticas count it: a charge at 00:30 on the 1st is of that month,
    not of the one before (calculations E9). `tz` is the zone of the car's owner (the server's when not given)."""
    if not isinstance(d, datetime.datetime):
        return f"{d.year:04d}-{d.month:02d}"
    return d.replace(tzinfo=datetime.timezone.utc).astimezone(tz or get_timezone()).strftime("%Y-%m")


async def summary(session: AsyncSession, vin: str, period: str = "all", frm: Optional[str] = None,
                  to: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Cost summary: totals per type, per month, per 100 km and the latest entries (`period` or `from`/`to`, services/periods.py).
    None when the car does not exist. Used by Costes and by the car book."""
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        return None
    tz = await zones.of_vin(session, vin)
    bounds = periods.resolve(period, frm, to, tz=tz)
    start = bounds[0]
    everything = periods.is_everything(period, frm, to)
    def within(column):
        """The period, filtered in SQL (it used to load every row of the car and filter in Python; performance audit B3).
        Rows without a date are left out, as before."""
        return and_(column.isnot(None), periods.condition(column, bounds))

    charges = (await session.execute(select(ChargingSession).where(ChargingSession.vin == vin, within(ChargingSession.start_time)))).scalars().all()
    refuels = (await session.execute(select(Refuel).where(Refuel.vin == vin, within(Refuel.timestamp)))).scalars().all()
    maint = (await session.execute(
        select(MaintenanceLog, MaintenanceItem).join(MaintenanceItem, MaintenanceLog.item_id == MaintenanceItem.id)
        .where(MaintenanceItem.vin == vin, within(MaintenanceLog.service_date)))).all()
    expenses = (await session.execute(select(Expense).where(Expense.vin == vin, within(Expense.date)))).scalars().all()
    sum_charges = round(sum(c.charge_cost or 0.0 for c in charges), 2)
    sum_refuels = round(sum(r.total_cost or 0.0 for r in refuels), 2)
    sum_maint = round(sum(m.cost or 0.0 for m, _ in maint), 2)
    sum_expenses = round(sum(e.amount or 0.0 for e in expenses), 2)
    loan, loan_dated = await loan_costs(session, vehicle, tz, bounds)
    sum_financing = round(sum(amount for _, amount in loan_dated), 2)
    purchase_date = vehicle.delivery_date or vehicle.registration_date          # the purchase counts from the delivery
    purchase = vehicle.purchase_price if (vehicle.purchase_price and (start is None or (purchase_date and purchase_date >= start))) else 0.0
    running = round(sum_charges + sum_refuels + sum_maint + sum_expenses + sum_financing, 2)

    # cost per 100 km: over the km the odometer moved while these costs were spent (services/odometer.py). «All» starts at the first
    # dated cost: it used to divide a month of costs by the km since the purchase, several times too low.
    dated = [c.start_time for c in charges] + [r.timestamp for r in refuels] + [m.service_date for m, _ in maint] + [e.date for e in expenses] \
        + [when for when, _ in loan_dated]
    span_start = (min(dated) if dated else None) if everything else bounds[0]
    km = await odometer.km_between(session, vehicle, span_start, bounds[1]) if (dated or not everything) else None
    if not km:                                               # no odometer readings for that span: the trips recorded in it
        # entities with one column, not an SQL SUM: db/history_view.py trims a limited account's history on ORM entity selects
        km = sum(d.distance_km or 0.0 for d in (await session.execute(
            select(Drive).options(load_only(Drive.distance_km)).where(Drive.vin == vin, within(Drive.start_time)))).scalars()) or None

    monthly: Dict[str, Dict[str, float]] = defaultdict(lambda: {"charges": 0.0, "refuels": 0.0, "maintenance": 0.0, "expenses": 0.0, "financing": 0.0})
    for c in charges:
        monthly[_month(c.start_time, tz)]["charges"] += c.charge_cost or 0.0
    for r in refuels:
        monthly[_month(r.timestamp, tz)]["refuels"] += r.total_cost or 0.0
    for m, _ in maint:
        monthly[_month(m.service_date, tz)]["maintenance"] += m.cost or 0.0
    for e in expenses:
        monthly[_month(e.date, tz)]["expenses"] += e.amount or 0.0
    for when, amount in loan_dated:
        monthly[_month(when, tz)]["financing"] += amount
    by_category: Dict[str, float] = defaultdict(float)
    for e in expenses:
        by_category[e.category] += e.amount or 0.0

    recent = (
        [{"type": "charge", "date": c.start_time.isoformat(), "title": c.address or "Carga", "amount": round(c.charge_cost or 0.0, 2),
          "detail": f"{energy_kwh(c):.1f} kWh", "id": c.id, "pending": not c.cost_mode} for c in charges]
        + [{"type": "refuel", "date": r.timestamp.isoformat(), "title": r.station or r.address or "Repostaje", "amount": round(r.total_cost or 0.0, 2),
            "detail": f"{r.liters or 0:.1f} L", "id": r.id, "pending": r.total_cost is None} for r in refuels]
        + [{"type": "maintenance", "date": m.service_date.isoformat(), "title": m.title or i.name, "amount": round(m.cost or 0.0, 2),
            "detail": MAINT_ORIGIN_LABEL.get(i.origin, "Mantenimiento"), "id": m.id, "pending": False} for m, i in maint]
        + [{"type": "expense", "date": e.date.isoformat(), "title": e.title, "amount": round(e.amount or 0.0, 2),
            "detail": EXPENSE_CATEGORIES.get(e.category, e.category), "id": e.id, "pending": False} for e in expenses]
    )
    recent.sort(key=lambda x: x["date"], reverse=True)

    return {
        "period": period, "custom_from": frm, "custom_to": to,
        "from": start.isoformat() if start else None,
        "vehicle": {"purchase_price": vehicle.purchase_price, "purchase_date": purchase_date.isoformat() if purchase_date else None,
                    "purchase_odometer": vehicle.purchase_odometer, "odometer": vehicle.odometer,
                    "charge_loss_pct": vehicle.charge_loss_pct or 0.0},
        "totals": {"purchase": round(purchase, 2), "charges": sum_charges, "refuels": sum_refuels, "maintenance": sum_maint, "expenses": sum_expenses,
                   "financing": sum_financing, "running": running, "all": round(running + purchase, 2)},
        "financing": loan,                                   # the loan as of today (whatever the period), None when not financed
        "energy": {"kwh": round(sum(energy_kwh(c) for c in charges), 1), "liters": round(sum(r.liters or 0.0 for r in refuels), 1)},
        "pending": {"charges": sum(1 for c in charges if not c.cost_mode), "refuels": sum(1 for r in refuels if r.total_cost is None)},
        "km": round(km, 0) if km else None,
        "per_100km": round(running / km * 100.0, 2) if km and km >= 50 else None,        # under 50 km the figure is meaningless
        "by_category": [{"key": k, "label": EXPENSE_CATEGORIES.get(k, k), "amount": round(v, 2)} for k, v in sorted(by_category.items(), key=lambda kv: -kv[1])],
        # «Coste por categoría» (owner, 09-12-2026): everything the running cost adds up, not only the expenses of «Gastos» — the
        # charges, refuels, workshop and loan, then each kind of expense; biggest first, only what is above zero
        "by_cost": _by_cost(sum_charges, sum_refuels, sum_maint, sum_financing, by_category),
        "monthly": [{"month": k, **{a: round(b, 2) for a, b in v.items()}} for k, v in sorted(monthly.items())][-12:],
        "recent": recent[:25],
    }
