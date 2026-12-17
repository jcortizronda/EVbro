"""Fuel statistics out of the refuel log: real consumption between full tanks, cost per 100 km, price per litre, days and km between refuels.

How consumption is measured (the only honest way with a fuel log): between two **full-tank** refuels, the litres poured in after
the first one, up to and including the second, are exactly what the car burned over the odometer distance between them. Refuels
in between that were not full just add their litres. A refuel is "full" when the user says so (`full_tank`) or, for a detected
one with no answer, when the gauge ended at `FULL_TANK_PCT` or more.

For a plug-in hybrid the figure is litres per 100 km of **all** the km driven, electric ones included: the combined consumption,
the number a driver pays for. Next to it, the **Consumo HEV**: the same litres over the km driven with the engine running, the
total km less the EV odometer's (services/fuel_consumption.py says what it is). The two counters at each full tank are those of the
trip that arrived at the pump or left from it (`ev_counters`, `_counters_at`): the car stands still while it is filled. Until
05-12-2026 the EV odometer was looked up by the exact odometer of the refuel and only 1 of 19 cars got the figure; by the nearest
trip end within 2 km and 36 h, 12 of the 16 full tanks EVbro detected find it (the typed ones are mostly from before the car
was in EVbro, with no trips to look in). The gauge-based estimate
(`gauge_l_per_100km`) uses the percentage the tank dropped between detected refuels times the tank size; it needs no full tanks
but inherits the gauge's coarseness.

With a period (`since`), every aggregate uses only what happened inside it (owner's decision, 05-12-2026): a gap between refuels
counts when both refuels are inside, and a stretch between full tanks when it starts inside. «This month» with one refuel has no
days, km or consumption between refuels; before, its gap to last month's refuel counted.
"""
from __future__ import annotations

import datetime
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.config import get_timezone

FULL_TANK_PCT = 95.0
MIN_SEGMENT_KM = 20.0            # shorter stretches between full tanks are noise (odometer rounding, a top-up next door)
# The floor is low on purpose: a plug-in hybrid driven mostly on electricity really does burn well under 1 l/100 km over a
# stretch between fill-ups (it was 1.0 until 2026-11-22, and such a stretch showed no consumption at all).
PLAUSIBLE_L_PER_100 = (0.3, 30.0)


NEAR_KM = 2.0                    # a trip end this close to a refuel's odometer is where the car was filled
NEAR_TIME = datetime.timedelta(hours=36)


def is_full(refuel) -> bool:
    if refuel.full_tank is not None:
        return bool(refuel.full_tank)
    return refuel.fuel_after_pct is not None and refuel.fuel_after_pct >= FULL_TANK_PCT


def _month(d: datetime.datetime, tz=None) -> str:
    """The local month of a stored (naive UTC) time, as Carga and Estadísticas count it: a charge at 00:30 on the 1st is of that month,
    not of the one before (calculations E9). `tz` is the zone of the car's owner (the server's when not given)."""
    if not isinstance(d, datetime.datetime):
        return f"{d.year:04d}-{d.month:02d}"
    return d.replace(tzinfo=datetime.timezone.utc).astimezone(tz or get_timezone()).strftime("%Y-%m")


async def ev_counters(session, vin: str) -> List[Tuple[datetime.datetime, float, float]]:
    """(time, odometer, EV odometer) at each end of the car's trips where both counters are known, by time. Trips keep them for
    good, unlike the raw readings (90 days)."""
    from sqlalchemy import select

    from app.db.models import Drive
    rows = (await session.execute(select(Drive.start_time, Drive.start_odometer, Drive.start_ev_odometer, Drive.end_time,
                                         Drive.end_odometer, Drive.end_ev_odometer).where(Drive.vin == vin))).all()
    points = []
    for start, start_odo, start_ev, end, end_odo, end_ev in rows:
        if start is not None and start_odo is not None and start_ev:
            points.append((start, float(start_odo), float(start_ev)))
        if end is not None and end_odo is not None and end_ev:
            points.append((end, float(end_odo), float(end_ev)))
    return sorted(points)


def _counters_at(points: List[Tuple[datetime.datetime, float, float]], refuel) -> Optional[Tuple[float, float]]:
    """The car's odometer and EV odometer where a refuel was: the trip end nearest to its odometer (then to its time) within
    `NEAR_KM` and `NEAR_TIME`. None without the refuel's odometer or such a trip end."""
    if not refuel.odometer:
        return None
    best = None
    for at, odometer, ev in points:
        km, seconds = abs(odometer - refuel.odometer), abs((at - refuel.timestamp).total_seconds())
        if km <= NEAR_KM and seconds <= NEAR_TIME.total_seconds() and (best is None or (km, seconds) < best[0]):
            best = ((km, seconds), (odometer, ev))
    return best[1] if best else None


def _mean(values: List[float]) -> Optional[float]:
    return round(sum(values) / len(values), 1) if values else None


def compute(refuels: Iterable, tank_liters: float, since: Optional[datetime.datetime] = None, tz=None,
            ev_points: Optional[List[Tuple[datetime.datetime, float, float]]] = None) -> Dict[str, Any]:
    """`refuels` in any order; `since` limits the aggregates to what happened inside the period: a gap or a stretch that began
    before it is left out (each refuel's own figures in `per_refuel` keep it). `tz` is the zone the months are of (the car's
    owner's; the server's when not given). `ev_points` (`ev_counters`) gives the stretches their Consumo HEV."""
    rows = sorted(refuels, key=lambda r: r.timestamp)
    counters = {r.id: _counters_at(ev_points, r) for r in rows if is_full(r)} if ev_points else {}
    per_refuel: Dict[int, Dict[str, Any]] = {}
    gap_from: Dict[int, datetime.datetime] = {}        # when the gap a refuel closes began (the previous refuel)
    stretch_from: Dict[int, datetime.datetime] = {}    # when the stretch between full tanks it closes began

    def inside(start: Optional[datetime.datetime]) -> bool:
        return since is None or (start is not None and start >= since)

    # 1. km and days since the previous refuel (any kind) and the gauge-based litres burned in between
    prev = None
    for r in rows:
        info: Dict[str, Any] = {"km_since_previous": None, "days_since_previous": None, "gauge_liters_burned": None}
        if prev is not None:
            gap_from[r.id] = prev.timestamp
        if prev is not None and r.timestamp > prev.timestamp:
            info["days_since_previous"] = round((r.timestamp - prev.timestamp).total_seconds() / 86400.0, 1)
        if prev is not None and prev.odometer and r.odometer and r.odometer > prev.odometer:
            info["km_since_previous"] = round(r.odometer - prev.odometer, 1)
        if prev is not None and prev.fuel_after_pct is not None and r.fuel_before_pct is not None and prev.fuel_after_pct > r.fuel_before_pct:
            info["gauge_liters_burned"] = round((prev.fuel_after_pct - r.fuel_before_pct) / 100.0 * tank_liters, 1)
        per_refuel[r.id] = info
        prev = r

    # 2. real consumption between full tanks
    last_full = None
    liters_since_full = 0.0
    for r in rows:
        info = per_refuel[r.id]
        info.update({"l_per_100km": None, "km_since_full": None, "l_per_100km_hev": None, "full": is_full(r)})
        if last_full is not None:
            liters_since_full += r.liters or 0.0
            if info["full"] and r.odometer and last_full.odometer and r.odometer > last_full.odometer:
                km = r.odometer - last_full.odometer
                if km >= MIN_SEGMENT_KM and liters_since_full > 0:
                    cons = liters_since_full / km * 100.0
                    if PLAUSIBLE_L_PER_100[0] <= cons <= PLAUSIBLE_L_PER_100[1]:
                        info["l_per_100km"] = round(cons, 1)
                        info["km_since_full"] = round(km, 1)
                        info["liters_since_full"] = round(liters_since_full, 1)
                        stretch_from[r.id] = last_full.timestamp
                        a, b = counters.get(last_full.id), counters.get(r.id)
                        hev_km = (b[0] - a[0]) - (b[1] - a[1]) if a and b and b[1] >= a[1] else None
                        if hev_km is not None and hev_km >= MIN_SEGMENT_KM \
                                and PLAUSIBLE_L_PER_100[0] <= liters_since_full / hev_km * 100.0 <= PLAUSIBLE_L_PER_100[1]:
                            info["l_per_100km_hev"] = round(liters_since_full / hev_km * 100.0, 1)
                            info["hev_km_since_full"] = round(hev_km, 1)
        # A full tank without km cannot close nor open a stretch: it is no anchor, and its litres go on adding to the stretch it is
        # in (calculations audit A17: it became the anchor and the litres of two stretches were lost)
        if info["full"] and r.odometer:
            last_full = r
            liters_since_full = 0.0

    # 3. aggregates over the period: only the gaps and stretches that began inside it
    selected = [r for r in rows if since is None or r.timestamp >= since]
    measured = [per_refuel[r.id] for r in selected if per_refuel[r.id]["l_per_100km"] is not None and inside(stretch_from.get(r.id))]
    seg_km = sum(i["km_since_full"] for i in measured)
    seg_l = sum(i["liters_since_full"] for i in measured)
    avg_cons = round(seg_l / seg_km * 100.0, 1) if seg_km else None
    hev = [i for i in measured if i["l_per_100km_hev"] is not None]
    hev_km = sum(i["hev_km_since_full"] for i in hev)
    hev_cons = round(sum(i["liters_since_full"] for i in hev) / hev_km * 100.0, 1) if hev_km else None
    gaps = [per_refuel[r.id] for r in selected if inside(gap_from.get(r.id))]

    gauge = [i for i in gaps if i["gauge_liters_burned"] is not None and i["km_since_previous"]]
    gauge_km = sum(i["km_since_previous"] for i in gauge)
    gauge_l = sum(i["gauge_liters_burned"] for i in gauge)
    gauge_cons = round(gauge_l / gauge_km * 100.0, 1) if gauge_km else None

    priced = [r for r in selected if r.total_cost is not None and r.liters]
    total_cost = round(sum(r.total_cost for r in priced), 2)
    priced_liters = sum(r.liters for r in priced)
    avg_price = round(total_cost / priced_liters, 3) if priced_liters else None
    consumption = avg_cons if avg_cons is not None else gauge_cons

    months: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"count": 0, "liters": 0.0, "cost": 0.0, "km": 0.0})
    for r in selected:
        m = months[_month(r.timestamp, tz)]
        m["count"] += 1
        m["liters"] += r.liters or 0.0
        m["cost"] += r.total_cost or 0.0
        m["km"] += (per_refuel[r.id]["km_since_previous"] or 0.0) if inside(gap_from.get(r.id)) else 0.0

    last = rows[-1] if rows else None
    return {
        "count": len(selected),
        "total_liters": round(sum(r.liters or 0.0 for r in selected), 1),
        "total_cost": total_cost,
        "unpriced": sum(1 for r in selected if r.total_cost is None),
        "avg_price_per_liter": avg_price,
        "l_per_100km": avg_cons,                       # between full tanks (real), over all the km: the combined consumption
        "l_per_100km_segments": len(measured),
        "l_per_100km_hev": hev_cons,                   # the same stretches, over the km with the engine running
        "l_per_100km_hev_segments": len(hev),
        "gauge_l_per_100km": gauge_cons,               # from the gauge drop (estimate)
        "fuel_cost_per_100km": round(avg_price * consumption, 2) if avg_price is not None and consumption is not None else None,
        "avg_km_between_refuels": _mean([i["km_since_previous"] for i in gaps if i["km_since_previous"]]),
        "avg_liters_per_refuel": _mean([r.liters for r in selected if r.liters]),
        # how often the car is refuelled (the range on a full tank it replaced said little for a plug-in hybrid: the tank ÷ a
        # consumption that counts the electric km gave thousands of km, 25-11-2026)
        "avg_days_between_refuels": _mean([i["days_since_previous"] for i in gaps if i["days_since_previous"] is not None]),
        "tank_liters": tank_liters,
        "last_refuel_at": last.timestamp.isoformat() if last else None,
        "months": [{"month": k, **{kk: (round(v, 1) if isinstance(v, float) else v) for kk, v in m.items()}}
                   for k, m in sorted(months.items(), reverse=True)],
        "per_refuel": per_refuel,
    }
