"""Dated deadlines: the insurance renewal (car sheet) and expenses with a «próxima fecha» (road tax, etc.).

Only reads the DB. Each alert carries a stable `key` with its band (warning, urgent, overdue): the poller sends each key once.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Expense, Vehicle
from app.i18n import M, Message
from app.timeutil import utcnow

WARN_DAYS = 30           # how early the alert starts
URGENT_DAYS = 7          # a second alert in the last week
# the insurance alerts earlier too, 60 and 45 days ahead: in Spain a policy renews itself unless the insurer is told a month before,
# so there must be time to compare offers and give notice (asked by the owner, 25-11-2026)
INSURANCE_EARLY_DAYS = (60, 45)
# What each deadline is called in the notice, without an article: it heads the line («Impuesto «IVTM»: faltan 30 días.»). With
# the article in fixed Spanish it was never translated and broke the agreement of the title (texts audit 4.1.8).
CATEGORY_LABEL = {"insurance": "Seguro", "tax": "Impuesto", "parking": "Garaje", "tolls": "Peajes", "fines": "Multa",
                  "wash": "Lavado", "accessories": "Accesorios", "other": "Gasto"}


def _alert(key: str, label: Message, due: datetime.date, today: datetime.date, early: tuple = ()) -> Optional[Dict[str, Any]]:
    """The alert for a deadline, or None while it is far. Its band (in the key) changes as the day nears, and each band alerts once:
    `early` adds bands before the usual 30 days (the insurance: 60 and 45), named after their day count (`d60`, `d45`)."""
    days = (due - today).days
    if days > max((WARN_DAYS, *early)):
        return None
    if days < 0:
        band = "overdue"
    elif days <= URGENT_DAYS:
        band = "urgent"
    elif days <= WARN_DAYS:
        band = "warning"
    else:
        band = f"d{min(d for d in early if d >= days)}"
    return {"key": f"{key}:{band}", "label": label, "remaining_days": days, "is_overdue": days < 0}


async def collect_renewals(session: AsyncSession, vin: str, now: Optional[datetime.datetime] = None, expenses: bool = True) -> List[Dict[str, Any]]:
    """The deadlines that are near. `expenses=False` leaves out those that come from an expense (the car sheet's insurance stays)."""
    now = now or utcnow()
    today = now.date()
    out: List[Dict[str, Any]] = []
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is not None and vehicle.insurance_renewal_date:
        a = _alert("insurance", M("Renovación del seguro"), vehicle.insurance_renewal_date.date(), today, INSURANCE_EARLY_DAYS)
        if a:
            out.append(a)

    if not expenses:
        return out
    # an expense with a «próxima fecha» stays current until a later one with the same category and title appears (next year's)
    rows = (await session.execute(select(Expense).where(Expense.vin == vin, Expense.next_due_date.is_not(None)))).scalars().all()
    latest: Dict[tuple, Expense] = {}
    for e in rows:
        k = (e.category, e.title.strip().lower())
        if k not in latest or e.date > latest[k].date:
            latest[k] = e
    for e in latest.values():
        # the insurance has its date on the car sheet: do not alert twice
        if e.category == "insurance" and vehicle is not None and vehicle.insurance_renewal_date:
            continue
        a = _alert(f"expense:{e.id}", M("{p0} «{p1}»", p0=M(CATEGORY_LABEL.get(e.category, "Gasto")), p1=e.title), e.next_due_date.date(), today,
                   INSURANCE_EARLY_DAYS if e.category == "insurance" else ())
        if a:
            out.append(a)
    return out
